import importlib
import time

import pytest
from fastapi.testclient import TestClient

from app import remote_access

REMOTE = ("192.0.2.20", 5000)
OTHER = ("192.0.2.21", 5000)
HOST = ("127.0.0.1", 5000)


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("EMAIL_DATA_DIR", str(tmp_path / "data"))
    from app import config, main
    importlib.reload(config)
    importlib.reload(main)
    return main.app


def _request(client: TestClient, name: str = "Pat's laptop") -> str:
    response = client.post("/api/access/request", json={"deviceName": name})
    assert response.status_code == 200
    return response.json()["requestId"]


def _code(host: TestClient, request_id: str) -> str:
    pending = host.get("/api/access/requests").json()["pending"]
    return next(p["code"] for p in pending if p["id"] == request_id)


def test_remote_needs_code_and_keeps_its_cookie(app):
    with TestClient(app, client=REMOTE) as remote:
        host = TestClient(app, client=HOST)
        session = remote.get("/api/session").json()
        assert session == session | {"isHost": False, "authorized": False, "accessCodeRequired": True}
        assert remote.get("/api/sources").status_code == 401
        assert remote.get("/api/models").status_code == 401

        request_id = _request(remote)
        pending = host.get("/api/access/requests").json()["pending"]
        assert [(p["name"], p["ip"]) for p in pending] == [("Pat's laptop", "192.0.2.20")]
        code = _code(host, request_id)
        assert len(code) == 6 and code.isdigit()

        response = remote.post("/api/access/verify", json={"requestId": request_id, "code": code})
        assert response.status_code == 200
        cookie = response.headers["set-cookie"].lower()
        assert "httponly" in cookie and "samesite=strict" in cookie and "max-age=34560000" in cookie

        assert remote.get("/api/session").json()["authorized"] is True
        assert remote.get("/api/sources").status_code == 200
        outcomes = host.get("/api/access/requests").json()
        assert outcomes["pending"] == []
        assert outcomes["outcomes"][-1]["result"] == "approved"

        # A new browser session with the same cookie is still authorized (the code is cached).
        token = remote.cookies.get(remote_access.COOKIE_NAME)
        with TestClient(app, client=REMOTE, cookies={remote_access.COOKIE_NAME: token}) as again:
            host = TestClient(app, client=HOST)
            assert again.get("/api/sources").status_code == 200
            devices = host.get("/api/access/devices").json()
            assert [d["name"] for d in devices] == ["Pat's laptop"]
            assert host.delete(f"/api/access/devices/{devices[0]['id']}").status_code == 200
            assert again.get("/api/sources").status_code == 401


def test_host_never_needs_a_code(app):
    with TestClient(app, client=HOST) as host:
        assert host.get("/api/session").json()["authorized"] is True
        assert host.get("/api/sources").status_code == 200
        assert host.post("/api/access/request", json={}).status_code == 400


def test_wrong_codes_are_limited(app):
    with TestClient(app, client=REMOTE) as remote:
        host = TestClient(app, client=HOST)
        request_id = _request(remote)
        code = _code(host, request_id)
        wrong = "000000" if code != "000000" else "111111"
        for left in (4, 3, 2, 1):
            response = remote.post("/api/access/verify", json={"requestId": request_id, "code": wrong})
            assert response.status_code == 400
            assert f"{left} attempt" in response.json()["detail"]
        assert remote.post("/api/access/verify", json={"requestId": request_id, "code": wrong}).status_code == 410
        # The request is gone, so even the right code no longer works.
        assert remote.post("/api/access/verify", json={"requestId": request_id, "code": code}).status_code == 410
        assert host.get("/api/access/requests").json()["outcomes"][-1]["result"] == "denied"


def test_code_is_bound_to_the_requesting_ip(app):
    with TestClient(app, client=REMOTE) as remote:
        host = TestClient(app, client=HOST)
        other = TestClient(app, client=OTHER)
        request_id = _request(remote)
        code = _code(host, request_id)
        assert other.post("/api/access/verify", json={"requestId": request_id, "code": code}).status_code == 410
        assert remote.post("/api/access/verify", json={"requestId": request_id, "code": code}).status_code == 200


def test_denied_and_expired_requests_cannot_be_used(app, monkeypatch):
    with TestClient(app, client=REMOTE) as remote:
        host = TestClient(app, client=HOST)
        denied = _request(remote)
        code = _code(host, denied)
        host.post(f"/api/access/requests/{denied}/deny")
        assert remote.post("/api/access/verify", json={"requestId": denied, "code": code}).status_code == 410

        expiring = _request(remote)
        code = _code(host, expiring)
        later = time.time() + remote_access.CODE_TTL_SECONDS + 1
        monkeypatch.setattr(remote_access.time, "time", lambda: later)
        assert remote.post("/api/access/verify", json={"requestId": expiring, "code": code}).status_code == 410
        assert host.get("/api/access/requests").json()["outcomes"][-1]["result"] == "expired"


def test_too_many_failures_lock_out_the_ip(app):
    with TestClient(app, client=REMOTE) as remote:
        host = TestClient(app, client=HOST)
        for _ in range(remote_access.MAX_FAILURES_PER_IP_PER_HOUR // remote_access.MAX_ATTEMPTS_PER_CODE):
            request_id = _request(remote)
            code = _code(host, request_id)
            wrong = "000000" if code != "000000" else "111111"
            for _ in range(remote_access.MAX_ATTEMPTS_PER_CODE):
                remote.post("/api/access/verify", json={"requestId": request_id, "code": wrong})
        assert remote.post("/api/access/request", json={}).status_code == 429


def test_access_code_can_be_turned_off(tmp_path, monkeypatch):
    monkeypatch.setenv("EMAIL_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("EMAIL_REQUIRE_ACCESS_CODE", "false")
    from app import config, main
    importlib.reload(config)
    importlib.reload(main)
    with TestClient(main.app, client=REMOTE) as remote:
        assert remote.get("/api/sources").status_code == 200
