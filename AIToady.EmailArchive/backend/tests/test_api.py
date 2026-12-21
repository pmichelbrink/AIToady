import importlib

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("EMAIL_DATA_DIR", str(tmp_path / "data"))
    from app import config, main
    importlib.reload(config)
    importlib.reload(main)
    return main.app


def _authorize(remote: TestClient, local: TestClient) -> None:
    request_id = remote.post("/api/access/request", json={"deviceName": "Laptop"}).json()["requestId"]
    code = local.get("/api/access/requests").json()["pending"][-1]["code"]
    assert remote.post("/api/access/verify", json={"requestId": request_id, "code": code}).status_code == 200


def test_host_only_endpoints_reject_remote_clients(client):
    with TestClient(client, client=("192.0.2.10", 5000)) as remote:
        local = TestClient(client, client=("127.0.0.1", 5000))
        _authorize(remote, local)
        assert remote.get("/api/session").json()["isHost"] is False
        assert remote.get("/api/sources").status_code == 200
        assert remote.post("/api/sources", json={"name": "x"}).status_code == 403
        assert remote.post("/api/scan", json={"path": "C:\\"}).status_code == 403
        assert remote.get("/api/jobs/current").status_code == 403
        assert remote.get("/api/access/requests").status_code == 403
        assert remote.get("/api/access/devices").status_code == 403


def test_browse_lists_folders_and_archives(client, tmp_path):
    tmp_path = tmp_path / "browse"
    tmp_path.mkdir()
    (tmp_path / "Takeout").mkdir()
    (tmp_path / "All mail.mbox").write_bytes(b"From x\n\n")
    (tmp_path / "noext").write_bytes(b"From y\n\n")
    (tmp_path / "notes.txt").write_text("hi")
    (tmp_path / ".hidden").write_text("x")
    with TestClient(client, client=("127.0.0.1", 5000)) as local:
        data = local.get("/api/browse", params={"path": str(tmp_path)}).json()
        assert [(e["name"], e["kind"]) for e in data["entries"]] == [
            ("Takeout", "folder"), ("All mail.mbox", "mbox"), ("noext", "mbox"), ("notes.txt", "file")]
        assert data["parent"] == str(tmp_path.resolve().parent)
        assert any(p["name"] == "Home" for p in data["places"])
        # A file path shows its folder; a missing path is an error.
        assert local.get("/api/browse", params={"path": str(tmp_path / "notes.txt")}).json()["path"] == str(tmp_path.resolve())
        assert local.get("/api/browse", params={"path": str(tmp_path / "missing")}).status_code == 400

    with TestClient(client, client=("192.0.2.10", 5000)) as remote:
        _authorize(remote, TestClient(client, client=("127.0.0.1", 5000)))
        assert remote.get("/api/browse").status_code == 403
        assert remote.post("/api/sources/x/open-folder").status_code == 403


def test_open_folder_opens_the_source_root(client, monkeypatch):
    from app import main
    opened = []
    monkeypatch.setattr(main, "open_in_file_manager", opened.append)
    with TestClient(client, client=("127.0.0.1", 5000)) as local:
        source = local.post("/api/sources", json={"name": "Home Mail"}).json()
        response = local.post("/api/sources/home-mail/open-folder")
        assert response.status_code == 200
        assert [str(p) for p in opened] == [source["path"]]
        assert local.post("/api/sources/missing/open-folder").status_code == 404


def test_host_can_create_source_and_attachment_paths_are_validated(client):
    with TestClient(client, client=("127.0.0.1", 5000)) as local:
        assert local.get("/api/session").json()["isHost"] is True
        created = local.post("/api/sources", json={"name": "Work Mail"}).json()
        assert created["slug"] == "work-mail"
        assert local.get("/api/sources/work-mail/attachments/" + "0" * 64).status_code == 404
        assert local.get("/api/sources/work-mail/attachments/..%2F..%2Fsource.json").status_code == 404
        assert local.get("/api/sources/work-mail/threads/..%2Fsource").status_code == 404
        assert local.get("/api/sources/..%2F..%2Fx/threads/abc").status_code == 404
