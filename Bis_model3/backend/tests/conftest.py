import os
import tempfile
import uuid

import pytest

# Isolate all automated test writes from production JSON files and live PostgreSQL database.
if os.environ.get("DATABASE_URL") and not os.environ.get("ISENSE_KEEP_DATABASE_URL"):
    _base_url, _db_name = os.environ["DATABASE_URL"].rsplit("/", 1)
    if _db_name != "isense_pytest_db":
        os.environ["DATABASE_URL"] = f"{_base_url}/isense_pytest_db"

TEST_STORAGE_DIR = tempfile.mkdtemp(prefix="isense-pytest-")
os.environ["ISENSE_STORAGE_DIR"] = TEST_STORAGE_DIR

os.environ["ISENSE_WHATSAPP_MESSAGES_FILE"] = os.path.join(
    TEST_STORAGE_DIR, "processed_whatsapp_messages.json"
)

os.environ["ISENSE_STORAGE_FILE"] = os.path.join(
    TEST_STORAGE_DIR, "isense_db.json"
)

os.environ["ISENSE_CONVERSATIONS_FILE"] = os.path.join(
    TEST_STORAGE_DIR, "conversations.json"
)

# Import the application only after configuring test storage.
from main import app

from fastapi.testclient import TestClient


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def register_user(client):
    def _register(requested_role="Manufacturer"):
        import main as main_module
        from security import create_access_token, hash_password

        unique = uuid.uuid4().hex[:10]
        user_id = f"usr-test-{unique[:6]}"
        new_user = {
            "id": user_id,
            "fullName": f"Test User {unique}",
            "email": f"test-{unique}@example.test",
            "passwordHash": hash_password("TestPassword@2026!"),
            "phone": "+919876543210",
            "userType": "Manufacturer",
            "organisation": "ISense Automated Tests",
            "emailVerified": True,
            "whatsappVerified": True,
            "accountStatus": "active",
        }
        main_module.users_db[user_id] = new_user
        token, session_id = create_access_token(user_id)
        main_module.sessions_db[session_id] = user_id

        return {
            "user": main_module.sanitize_user(new_user),
            "headers": {
                "Authorization": f"Bearer {token}"
            }
        }

    return _register


@pytest.fixture
def auth_header(register_user):
    return register_user()["headers"]


@pytest.fixture
def second_auth_header(register_user):
    return register_user()["headers"]


@pytest.fixture
def owner_application(client, auth_header):
    response = client.post(
        "/api/applications",
        headers=auth_header,
        json={
            "productName": "Automated Test LED Lamp",
            "productCategory": "Electronics & Lighting",
            "manufacturer": "ISense Test Manufacturer",
            "countryOfOrigin": "India",
            "description": "Temporary application for automated security testing."
        }
    )

    assert response.status_code == 200, response.text
    return response.json()


@pytest.fixture(autouse=True)
def reset_api_rate_limiter_between_tests():
    """Prevent cross-test accumulation in the shared in-memory API rate limiter without disabling rate limiting."""
    import main as main_module
    with main_module._api_rate_limiter._lock:
        main_module._api_rate_limiter._hits.clear()
    yield
