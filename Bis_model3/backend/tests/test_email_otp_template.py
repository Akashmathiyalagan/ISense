import re
import time
from unittest.mock import MagicMock, patch
import pytest
from fastapi.testclient import TestClient

import main
from email_templates import build_otp_email_content
from registration_store import RegistrationError, RegistrationStore


@pytest.fixture
def client():
    return TestClient(main.app)


def test_otp_email_template_html_and_plain_text_design_and_gmail_rules():
    test_otp = "482913"
    for purpose, expected_subj in [
        ("EMAIL_VERIFICATION", "Your ISense verification code"),
        ("LOGIN_VERIFICATION", "Your ISense login verification code"),
        ("PASSWORD_RESET", "Your ISense password reset code"),
    ]:
        subj, plain, html = build_otp_email_content(
            otp=test_otp,
            purpose=purpose,
            expiry_minutes=10,
            recipient_name="QA User",
        )
        assert subj == expected_subj
        assert test_otp in plain
        assert test_otp in html
        assert "10 minutes" in plain
        assert "10 minutes" in html
        assert "If you did not request this code, you can safely ignore this email." in plain
        assert "If you did not request this code, you can safely ignore this email." in html
        assert "ISense" in html
        # No OTP in URLs or tracking links
        assert f"={test_otp}" not in html
        assert f"/{test_otp}" not in html
        # Mobile viewport meta tag
        assert 'name="viewport"' in html


def test_send_transactional_email_sends_multipart_html_and_text():
    captured_msgs = []

    class FakeSMTP:
        def __init__(self, host, port, timeout=15):
            pass
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def ehlo(self):
            pass
        def starttls(self):
            pass
        def login(self, u, p):
            pass
        def send_message(self, msg):
            captured_msgs.append(msg)

    with patch.dict("os.environ", {
        "SMTP_HOST": "smtp.example.com",
        "SMTP_PORT": "587",
        "SMTP_USERNAME": "mailer@example.com",
        "SMTP_PASSWORD": "redacted-test-value",
        "SMTP_FROM_EMAIL": "noreply@isense.local",
        "SMTP_FROM_NAME": "ISense",
    }), patch("smtplib.SMTP", FakeSMTP):
        main.send_registration_email_otp("user@example.com", "482913", "QA Tester")

    assert len(captured_msgs) == 1
    msg = captured_msgs[0]
    assert msg["Subject"] == "Your ISense verification code"
    assert msg.is_multipart()
    parts = {p.get_content_type(): p.get_content() for p in msg.get_payload()}
    assert "text/plain" in parts
    assert "text/html" in parts
    assert "482913" in parts["text/plain"]
    assert "482913" in parts["text/html"]


def test_otp_security_expiry_incorrect_reuse_cooldown_and_lockout(tmp_path):
    store = RegistrationStore(db_path=str(tmp_path / "reg.sqlite3"))
    reg = store.initiate_registration(
        full_name="QA Manufacturer",
        company_name="QA Co",
        raw_email="qa_otp@example.com",
        raw_phone="+919876543210",
        password="TestPass!234",
    )
    reg_id = reg["registrationId"]

    issued = store.issue_otp(reg_id, "EMAIL_VERIFICATION")
    otp = issued["otp"]
    assert re.match(r"^\d{6}$", otp)

    # 1. Resend cooldown enforced (< 60s)
    with pytest.raises(RegistrationError) as cooldown_err:
        store.issue_otp(reg_id, "EMAIL_VERIFICATION")
    assert cooldown_err.value.status_code == 429

    # 2. Incorrect OTP rejected
    with pytest.raises(RegistrationError) as wrong_err:
        store.verify_otp(reg_id, "EMAIL_VERIFICATION", "000000" if otp != "000000" else "111111")
    assert wrong_err.value.status_code == 400

    # 3. Successful verification
    ok = store.verify_otp(reg_id, "EMAIL_VERIFICATION", otp)
    assert ok["emailVerified"] is True

    # 4. Single-use reuse prevented
    with pytest.raises(RegistrationError):
        store.verify_otp(reg_id, "EMAIL_VERIFICATION", otp)

    # 5. Attempt lockout after 5 wrong guesses on WhatsApp OTP
    wa_issued = store.issue_otp(reg_id, "WHATSAPP_VERIFICATION")
    wrong_wa = "000000" if wa_issued["otp"] != "000000" else "111111"
    for _ in range(5):
        with pytest.raises(RegistrationError):
            store.verify_otp(reg_id, "WHATSAPP_VERIFICATION", wrong_wa)
    with pytest.raises(RegistrationError) as lock_err:
        store.verify_otp(reg_id, "WHATSAPP_VERIFICATION", wa_issued["otp"])
    assert lock_err.value.status_code in (400, 429)

    # 6. Expiry enforced on fresh registration challenge
    reg2 = store.initiate_registration(
        full_name="QA Manufacturer 2",
        company_name="QA Co 2",
        raw_email="qa_otp_exp@example.com",
        raw_phone="+919876543211",
        password="TestPass!234",
    )
    exp_issued = store.issue_otp(reg2["registrationId"], "EMAIL_VERIFICATION")
    with store._connect() as conn:
        conn.execute("UPDATE otp_challenges SET expires_at = ? WHERE id = ?", (time.time() - 5, exp_issued["challengeId"]))
    with pytest.raises(RegistrationError) as exp_err:
        store.verify_otp(reg2["registrationId"], "EMAIL_VERIFICATION", exp_issued["otp"])
    assert "expired" in exp_err.value.message.lower()
