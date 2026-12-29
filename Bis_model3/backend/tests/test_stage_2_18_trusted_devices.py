from contextlib import contextmanager
from starlette.requests import Request
from starlette.responses import Response

import main


def _request(user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/130.0.0.0 Safari/537.36", cookies=None):
    headers = [(b"user-agent", user_agent.encode("latin-1"))]
    if cookies:
        cookie_header = "; ".join(f"{key}={value}" for key, value in cookies.items())
        headers.append((b"cookie", cookie_header.encode("latin-1")))
    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": "POST",
        "scheme": "https",
        "path": "/api/auth/login",
        "raw_path": b"/api/auth/login",
        "query_string": b"",
        "headers": headers,
        "server": ("isense.test", 443),
        "client": ("203.0.113.10", 50000),
    }
    return Request(scope)


class _FakeQuery:
    def __init__(self, result=None):
        self.result = result

    def filter(self, *args, **kwargs):
        return self

    def with_for_update(self):
        return self

    def one_or_none(self):
        return self.result


class _FakeSession:
    def __init__(self, result=None):
        self.result = result
        self.added = []

    def query(self, model):
        return _FakeQuery(self.result)

    def add(self, value):
        self.added.append(value)


def test_device_label_detects_common_browser_and_platform():
    assert main._device_label("Mozilla/5.0 Chrome/130.0 Windows NT 10.0") == "Chrome on Windows"
    assert main._device_label("Mozilla/5.0 Firefox/130.0 Android 14") == "Firefox on Android"
    assert main._device_label("unknown") == "Unknown browser on Unknown device"


def test_new_device_is_registered_with_hashed_token_and_http_only_cookie(monkeypatch):
    session = _FakeSession()
    @contextmanager
    def fake_rls_db(user_id, role):
        yield session

    monkeypatch.setattr(main, "get_database_url", lambda: "postgresql://configured")
    monkeypatch.setattr(main, "get_rls_db", fake_rls_db)
    request = _request()
    response = Response()

    recognised = main._remember_login_device(
        {"id": "usr-test", "role": "manufacturer"},
        request,
        response,
    )

    assert recognised is False
    assert len(session.added) == 1
    device = session.added[0]
    assert device.user_id == "usr-test"
    assert len(device.device_token_hash) == 64
    cookie = response.headers["set-cookie"].lower()
    assert "isense_device=" in cookie
    raw_cookie_value = response.headers["set-cookie"].split("isense_device=", 1)[1].split(";", 1)[0]
    import hashlib
    assert hashlib.sha256(raw_cookie_value.encode("utf-8")).hexdigest() == device.device_token_hash
    assert "httponly" in cookie
    assert "samesite=lax" in cookie


def test_existing_device_is_recognised_and_refreshed(monkeypatch):
    import hashlib
    from datetime import datetime, timezone

    raw_token = "previous-device-secret"
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()

    class ExistingDevice:
        device_token_hash = token_hash
        device_name = "Old browser"
        user_agent = None
        last_ip = None
        last_seen_at = None
        last_login_at = None

    session = _FakeSession(ExistingDevice())

    @contextmanager
    def fake_rls_db(user_id, role):
        yield session

    monkeypatch.setattr(main, "get_database_url", lambda: "postgresql://configured")
    monkeypatch.setattr(main, "get_rls_db", fake_rls_db)
    request = _request(cookies={"isense_device": raw_token})
    response = Response()

    recognised = main._remember_login_device(
        {"id": "usr-test", "role": "manufacturer"},
        request,
        response,
    )

    assert recognised is True
    assert session.added == []
    assert session.result.last_seen_at is not None
    assert session.result.last_login_at is not None
    assert "isense_device=" not in response.headers.get("set-cookie", "")


def test_device_recognition_does_not_work_without_database(monkeypatch):
    monkeypatch.setattr(main, "get_database_url", lambda: "")
    response = Response()

    recognised = main._remember_login_device(
        {"id": "usr-test", "role": "manufacturer"},
        _request(),
        response,
    )

    assert recognised is False
    assert "set-cookie" not in response.headers



def test_ip_network_risk_signal_ignores_host_changes_within_same_subnet():
    assert main._same_ip_network("192.0.2.10", "192.0.2.220") is True
    assert main._same_ip_network("192.0.2.10", "192.0.3.10") is False
    assert main._same_ip_network("2001:db8:abcd:1::1", "2001:db8:abcd:1::9") is True
    assert main._same_ip_network("2001:db8:abcd:1::1", "2001:db8:abcd:2::1") is False
