import hashlib
import importlib

import pytest
from fastapi.testclient import TestClient

from app.attachments import parse_attachment_query
from app.details import INDEX_META_KEY
from app.extractor import Extractor
from app.jobs import Job

from .helpers import make_message, write_mbox

HOST = ("127.0.0.1", 5000)
PHOTO = b"\xff\xd8\xff fake jpeg"
PHOTO_SHA = hashlib.sha256(PHOTO).hexdigest()


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("EMAIL_DATA_DIR", str(tmp_path / "data"))
    from app import config, main
    importlib.reload(config)
    importlib.reload(main)
    return main.app


def extract(source, tmp_path, messages, name="a.mbox"):
    job = Job("extract", source.slug, tmp_path / "logs")
    Extractor(source, job).run([write_mbox(tmp_path / name, messages)])


@pytest.fixture
def mail(app, tmp_path):
    with TestClient(app, client=HOST) as client:
        client.post("/api/sources", json={"name": "Mail"})
        from app import main
        source = main.app.state.store.get("mail")
        extract(source, tmp_path, [
            make_message("<a@x>", "Invoice March", "See attached.", attachment=("Invoice_2024-03.pdf", b"%PDF march")),
            make_message("<b@x>", "Photo", "Here you go.", attachment=("Unnamed.jpg", PHOTO),
                         date="Tue, 02 Jan 2024 10:00:00 +0000"),
            make_message("<c@x>", "Fw: Photo", "Again.", attachment=("Unnamed.jpg", PHOTO),
                         date="Wed, 03 Jan 2024 10:00:00 +0000"),
        ])
        yield client, source


def search(client, **params):
    response = client.get("/api/sources/mail/details-search", params=params)
    assert response.status_code == 200, response.text
    return response.json()


def test_attachment_by_original_name_is_case_insensitive_substring(mail):
    client, _ = mail
    data = search(client, attachment="invoice_2024")
    assert data["total"] == 1
    message = data["results"][0]
    assert message["subject"] == "Invoice March"
    att = message["attachments"][0]
    assert (att["filename"], att["matched"]) == ("Invoice_2024-03.pdf", True)
    assert att["diskName"].endswith(".pdf")
    assert client.get(att["url"]).content == b"%PDF march"


def test_attachment_by_disk_name_hash_prefix_or_path(mail):
    client, source = mail
    disk_name = f"{PHOTO_SHA}.jpg"
    for q in (disk_name, PHOTO_SHA, PHOTO_SHA[:10], PHOTO_SHA.upper(),
              str(source.attachments_dir / PHOTO_SHA[:2] / disk_name)):
        data = search(client, attachment=q)
        assert data["total"] == 2, q
        assert [r["subject"] for r in data["results"]] == ["Fw: Photo", "Photo"]  # newest first
        assert {a["diskName"] for r in data["results"] for a in r["attachments"]} == {disk_name}
    assert data["results"][0]["attachments"][0]["diskPath"] == str(source.attachments_dir / PHOTO_SHA[:2] / disk_name)


def test_like_wildcards_are_literal(mail):
    client, _ = mail
    assert search(client, attachment="%")["total"] == 0
    assert search(client, attachment="_")["total"] == 1  # only "Invoice_2024-03.pdf" has an underscore


def test_existing_sources_are_backfilled(mail):
    client, source = mail
    conn = source.connect()
    conn.execute("DELETE FROM attachment_refs")
    conn.execute("DELETE FROM message_meta")
    conn.execute("DELETE FROM meta WHERE key = ?", (INDEX_META_KEY,))
    conn.commit()
    conn.close()
    assert search(client, attachment="unnamed")["total"] == 2
    assert search(client, subject="invoice")["total"] == 1


def test_merged_threads_keep_one_set_of_rows(mail, tmp_path):
    client, source = mail
    # A reply referencing both photo emails merges their conversations.
    extract(source, tmp_path, [make_message("<d@x>", "Re: Photo", "Nice", references="<b@x> <c@x>",
                                            date="Thu, 04 Jan 2024 10:00:00 +0000")], name="b.mbox")
    data = search(client, attachment=PHOTO_SHA)
    assert data["total"] == 2
    assert len({r["threadId"] for r in data["results"]}) == 1
    assert search(client)["total"] == 4  # no duplicate message rows after the merge


def test_parse_attachment_query():
    assert parse_attachment_query('  "C:\\data\\attachments\\07\\07c170a35f71.jpg" ') == (
        "07c170a35f71.jpg", "07c170a35f71")
    assert parse_attachment_query("report.pdf") == ("report.pdf", None)
    assert parse_attachment_query("cafe12") == ("cafe12", "cafe12")
