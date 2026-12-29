import base64
import os

from account_security import (
    consume_recovery_code,
    decrypt_totp_secret,
    encrypt_totp_secret,
    generate_recovery_codes,
    hash_recovery_code,
    verify_totp,
)


def test_totp_matches_rfc6238_sha1_vector():
    # RFC 6238 Appendix B, SHA-1, timestamp 59, 8-digit vector truncated
    # The ISense implementation uses the interoperable 6-digit authenticator format.
    secret = base64.b32encode(b"12345678901234567890").decode("ascii").rstrip("=")
    assert verify_totp(secret, "287082", at_time=59, window=0)


def test_totp_rejects_wrong_length_and_wrong_code():
    secret = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
    assert not verify_totp(secret, "12345", at_time=59, window=0)
    assert not verify_totp(secret, "000000", at_time=59, window=0)


def test_totp_secret_is_encrypted_at_rest(monkeypatch):
    from cryptography.fernet import Fernet
    monkeypatch.setenv("ISENSE_MFA_ENCRYPTION_KEY", Fernet.generate_key().decode("ascii"))
    secret = "JBSWY3DPEHPK3PXP"
    encrypted = encrypt_totp_secret(secret)
    assert encrypted != secret
    assert decrypt_totp_secret(encrypted) == secret


def test_recovery_code_is_one_time_and_stored_as_hash():
    codes = generate_recovery_codes(3)
    hashes = [hash_recovery_code(code) for code in codes]
    assert all(code not in stored for code, stored in zip(codes, hashes))
    accepted, remaining = consume_recovery_code(codes[1], hashes)
    assert accepted is True
    assert len(remaining) == 2
    accepted_again, unchanged = consume_recovery_code(codes[1], remaining)
    assert accepted_again is False
    assert unchanged == remaining



def test_webauthn_server_api_can_build_registration_and_authentication_options():
    import json
    from webauthn import generate_authentication_options, generate_registration_options
    from webauthn.helpers import options_to_json
    from webauthn.helpers.structs import (
        AuthenticatorSelectionCriteria,
        PublicKeyCredentialDescriptor,
        ResidentKeyRequirement,
        UserVerificationRequirement,
    )

    registration = generate_registration_options(
        rp_id="localhost",
        rp_name="ISense",
        user_id=b"test-user-123",
        user_name="test@example.com",
        user_display_name="ISense Test User",
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.PREFERRED,
            user_verification=UserVerificationRequirement.REQUIRED,
        ),
    )
    assert json.loads(options_to_json(registration))["challenge"]

    authentication = generate_authentication_options(
        rp_id="localhost",
        allow_credentials=[PublicKeyCredentialDescriptor(id=b"test-credential-id")],
        user_verification=UserVerificationRequirement.REQUIRED,
    )
    assert json.loads(options_to_json(authentication))["challenge"]
