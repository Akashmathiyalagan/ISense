"""
One-time, local-development-only Super Admin bootstrap CLI.

Usage (inside backend/ or isense_rag_backend container):
    python -m commands.bootstrap_super_admin --email "user@example.com"

Usage (from Bis_model3/ root):
    python -m backend.commands.bootstrap_super_admin --email "user@example.com"
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from sqlalchemy import func, select, text

# Ensure backend/ is importable whether invoked as `commands.*` or `backend.commands.*`
_BACKEND_DIR = str(Path(__file__).resolve().parent.parent)
if _BACKEND_DIR not in sys.path:
    sys.path.insert(0, _BACKEND_DIR)

from admin_operations import CANONICAL_ROLES  # noqa: E402
from db.database import get_database_url, get_db, init_db_engine  # noqa: E402
from db.models import AccountTombstone, User  # noqa: E402
from db.repository import PostgresRepository  # noqa: E402


class BootstrapError(RuntimeError):
    """Controlled failure raised when bootstrap preconditions are not met."""


def _validate_local_environment() -> str:
    app_env = (os.getenv("APP_ENV") or "development").strip().lower()
    if app_env in {"production", "prod", "staging"}:
        raise BootstrapError(
            f"Bootstrap refused: APP_ENV='{app_env}' is not a local development environment."
        )
    db_url = get_database_url()
    if not db_url:
        raise BootstrapError("Bootstrap refused: DATABASE_URL is not configured.")
    lowered = db_url.lower()
    if "supabase.co" in lowered or "supabase.com" in lowered:
        raise BootstrapError("Bootstrap refused: remote Supabase database targets are forbidden.")
    return app_env


def bootstrap_super_admin(
    *,
    email: str,
    confirm_callback: Optional[Callable[[Dict[str, Any]], bool]] = None,
    auto_confirm: bool = False,
) -> Dict[str, Any]:
    """
    Transactionally promote one verified active user to super_admin when no
    active super_admin currently exists.
    """
    app_env = _validate_local_environment()
    norm_email = (email or "").strip().lower()
    if not norm_email or "@" not in norm_email:
        raise BootstrapError("A valid registered email address is required.")

    init_db_engine()

    with get_db() as session:
        # Serialize concurrent bootstrap attempts across processes
        session.execute(text("SELECT pg_advisory_xact_lock(hashtext('isense_bootstrap_super_admin'))"))

        active_super_count = int(
            session.execute(
                select(func.count())
                .select_from(User)
                .where(User.role == "super_admin", User.account_status == "active")
            ).scalar_one()
            or 0
        )
        if active_super_count > 0:
            raise BootstrapError(
                "Bootstrap rejected: an active super_admin account already exists."
            )

        user = session.execute(
            select(User)
            .where(func.lower(User.email) == norm_email)
            .with_for_update()
        ).scalar_one_or_none()
        if not user:
            raise BootstrapError(f"Bootstrap rejected: no registered user found for '{norm_email}'.")

        tombstoned = session.execute(
            select(AccountTombstone.user_id).where(AccountTombstone.user_id == user.id)
        ).scalar_one_or_none()
        if tombstoned or (user.account_status or "").strip().lower() != "active":
            raise BootstrapError(
                f"Bootstrap rejected: account '{norm_email}' is not active (status={user.account_status})."
            )

        if not bool(user.email_verified):
            raise BootstrapError(
                f"Bootstrap rejected: account '{norm_email}' has not completed email verification."
            )

        if user.role == "super_admin":
            raise BootstrapError(f"Bootstrap rejected: '{norm_email}' is already super_admin.")

        summary = {
            "id": user.id,
            "fullName": user.full_name,
            "email": user.email,
            "organisation": user.organisation,
            "currentRole": user.role,
            "accountStatus": user.account_status,
            "emailVerified": bool(user.email_verified),
            "environment": app_env,
        }

        if not auto_confirm:
            if confirm_callback is None:
                raise BootstrapError("Explicit operator confirmation is required.")
            if not confirm_callback(summary):
                raise BootstrapError("Bootstrap cancelled by operator.")

        promoted, revoked_sessions = PostgresRepository.change_role_tx(
            session,
            user_id=user.id,
            new_role="super_admin",
            new_user_type=CANONICAL_ROLES["super_admin"],
            actor_id="system:bootstrap_super_admin",
            actor_role="super_admin",
            reason="Initial local development super_admin bootstrap",
        )
        return {
            "status": "promoted",
            "userId": promoted.id,
            "email": promoted.email,
            "role": promoted.role,
            "userType": promoted.user_type,
            "revokedSessions": revoked_sessions,
            "version": promoted.version,
        }


def _interactive_confirm(summary: Dict[str, Any]) -> bool:
    print("\nTarget Account Eligible for Initial Super Admin Bootstrap:")
    print(f"  User ID      : {summary['id']}")
    print(f"  Full Name    : {summary['fullName']}")
    print(f"  Email        : {summary['email']}")
    print(f"  Organisation : {summary['organisation']}")
    print(f"  Current Role : {summary['currentRole']}")
    print(f"  Status       : {summary['accountStatus']} (email_verified={summary['emailVerified']})")
    print(f"  Environment  : {summary['environment']}")
    answer = input("\nType PROMOTE to grant super_admin to this account: ").strip()
    return answer == "PROMOTE"


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="One-time local development bootstrap for the initial ISense super_admin account."
    )
    parser.add_argument("--email", required=True, help="Email of an existing verified active user.")
    parser.add_argument(
        "--yes",
        action="store_true",
        help="Confirm promotion non-interactively (for scripted local setup).",
    )
    args = parser.parse_args(argv)

    try:
        result = bootstrap_super_admin(
            email=args.email,
            confirm_callback=_interactive_confirm,
            auto_confirm=bool(args.yes),
        )
    except BootstrapError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"ERROR: Bootstrap failed ({type(exc).__name__}).", file=sys.stderr)
        return 1

    print(
        f"SUCCESS: Promoted {result['email']} ({result['userId']}) to "
        f"{result['role']} ({result['userType']}); revokedSessions={result['revokedSessions']}."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
