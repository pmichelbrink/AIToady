import hashlib
import time

import pytest
from fastapi.testclient import TestClient

from app.sender_filters import Rule, SenderFilter, normalize_rule, registrable_domain

from .helpers import make_message
from .test_attachments import HOST, app, extract  # noqa: F401  (app is a fixture)

ME = "Tammy <tammy@gmail.com>"
UNSUB = {"List-Unsubscribe": "<mailto:unsubscribe@example.com>"}


def _date(day: int) -> str:
    return f"Mon, {day:02d} Jan 2024 10:00:00 +0000"


def _archive(prefix: str, start: int = 1):
    n = start
    messages = []

    def add(sender, subject, headers=None, to=ME):
        nonlocal n
        messages.append(make_message(f"<{prefix}{n}@x>", subject, f"Body {n}", sender=sender, to=to,
                                     date=_date(n % 28 + 1), headers=headers))
        n += 1

    for _ in range(3):
        add("Facebook <notification@facebookmail.com>", "John Doe posted a new comment", UNSUB)
    for _ in range(2):
        add("Facebook <groups@groups.facebookmail.com>", "New posts in Neighbors", UNSUB)
    for _ in range(3):
        add("Shop <news@shop.example>", "Big sale this weekend", UNSUB)
    for _ in range(3):
        add("Bank <noreply@bank.example>", "Your statement is ready")
    for _ in range(3):
        add("Bob <bob@gmail.com>", "Lunch?")
    add(ME, "Re: Lunch?", to="Bob <bob@gmail.com>")  # the user writes back to Bob
    return messages


@pytest.fixture
def mail(app, tmp_path):  # noqa: F811
    with TestClient(app, client=HOST) as client:
        client.post("/api/sources", json={"name": "Mail"})
        from app import main
        source = main.app.state.store.get("mail")
        extract(source, tmp_path, _archive("a"))
        yield client, source


def _items(client):
    return {i["pattern"]: i for i in client.get("/api/sources/mail/skip-senders").json()["items"]}


def test_suggestions_find_notification_senders_and_start_unchecked(mail):
    client, _ = mail
    items = _items(client)
    assert set(items) == {"facebookmail.com", "news@shop.example", "noreply@bank.example"}
    fb = items["facebookmail.com"]
    assert fb["kind"] == "domain" and fb["messages"] == 5
    assert fb["addresses"] == ["notification@facebookmail.com", "groups@groups.facebookmail.com"]
    assert {"social network", "bulk mail", "never written to"} <= set(fb["reasons"])
    assert "bulk mail" in items["news@shop.example"]["reasons"]
    assert "automated address" in items["noreply@bank.example"]["reasons"]
    assert not any(i["enabled"] for i in items.values())  # nothing skipped until the user chooses


def test_checked_senders_are_skipped_and_unchecking_brings_them_back(mail, tmp_path):
    client, source = mail
    assert client.put("/api/sources/mail/skip-senders",
                      json={"rules": [{"pattern": "facebookmail.com", "enabled": True},
                                      {"pattern": "noreply@bank.example", "enabled": False}]}).json()["enabled"] == 1
    assert _items(client)["facebookmail.com"]["enabled"] is True

    from app.extractor import Extractor
    from app.jobs import Job
    from .helpers import write_mbox
    second = _archive("b", start=100)
    job = Job("extract", source.slug, tmp_path / "logs")
    Extractor(source, job).run([write_mbox(tmp_path / "b.mbox", second)])
    assert job.stats["skippedSenders"] == 5          # 3 + 2 Facebook emails, including the subdomain
    assert job.stats["messagesNew"] == len(second) - 5
    fb_rows = client.get("/api/sources/mail/details-search", params={"sender": "facebookmail"}).json()
    assert fb_rows["total"] == 5                      # only the first archive's, extracted before the rule

    client.put("/api/sources/mail/skip-senders", json={"rules": [{"pattern": "facebookmail.com", "enabled": False}]})
    job = Job("extract", source.slug, tmp_path / "logs")
    Extractor(source, job).run([tmp_path / "b.mbox"])
    assert job.stats["skippedSenders"] == 0
    assert job.stats["messagesNew"] == 5              # the skipped ones are picked up now
    history = client.get("/api/sources/mail/archives").json()
    assert history[1]["skipped"] == 5


def test_manual_rules_are_kept_and_validated(mail):
    client, _ = mail
    client.put("/api/sources/mail/skip-senders",
               json={"rules": [{"pattern": "@Updates.Example.com", "enabled": False, "manual": True}]})
    items = _items(client)
    assert items["updates.example.com"]["manual"] is True and items["updates.example.com"]["suggested"] is False
    bad = client.put("/api/sources/mail/skip-senders", json={"rules": [{"pattern": "not a sender"}]})
    assert bad.status_code == 400


def test_skip_settings_are_host_only(app):  # noqa: F811
    with TestClient(app, client=("192.0.2.30", 5000)) as remote:
        from .test_api import _authorize
        _authorize(remote, TestClient(app, client=HOST))
        assert remote.get("/api/sources/mail/skip-senders").status_code == 403
        assert remote.put("/api/sources/mail/skip-senders", json={"rules": []}).status_code == 403


def test_removing_checked_senders_from_extracted_emails(mail, tmp_path):
    client, source = mail
    from app.extractor import Extractor
    from app.jobs import Job
    from app.sender_purge import run_purge
    from .helpers import write_mbox
    # A conversation with a friend that a bank notification replied into, plus a lone bank email
    # carrying an attachment.
    thread = [
        make_message("<t1@x>", "Account question", "Is my account fine?", sender=ME, to="Bob <bob@gmail.com>"),
        make_message("<t2@x>", "Re: Account question", "Automated reply", sender="Bank <noreply@bank.example>",
                     to=ME, in_reply_to="<t1@x>", references="<t1@x>", date=_date(2)),
        make_message("<t3@x>", "Statement", "Attached.", sender="Bank <noreply@bank.example>", to=ME,
                     date=_date(3), attachment=("statement.pdf", b"%PDF statement only")),
    ]
    Extractor(source, Job("extract", source.slug, tmp_path / "logs")).run([write_mbox(tmp_path / "t.mbox", thread)])
    conn = source.connect()
    thread_id, statement_thread = (conn.execute("SELECT thread_id FROM message_meta WHERE subject = ?", (s,)).fetchone()[0]
                                   for s in ("Account question", "Statement"))
    t1_key = conn.execute("SELECT message_key FROM message_meta WHERE subject = 'Account question'").fetchone()[0]
    t2_key = conn.execute("SELECT message_key FROM message_meta WHERE subject = 'Re: Account question'").fetchone()[0]
    conn.close()
    pdf_sha = hashlib.sha256(b"%PDF statement only").hexdigest()
    pdf = source.attachment_file(pdf_sha)
    assert pdf is not None and pdf.is_file()

    client.put("/api/sources/mail/skip-senders",
               json={"rules": [{"pattern": "facebookmail.com", "enabled": True},
                               {"pattern": "noreply@bank.example", "enabled": True}]})
    preview = client.get("/api/sources/mail/skip-senders/remove").json()
    assert preview == {"messages": 10, "threads": 10, "threadsDeleted": 9}  # 5 Facebook + 3 + 2 bank

    job = Job("remove", source.slug, tmp_path / "logs")
    run_purge(job, source)
    assert job.stats["messagesRemoved"] == 10
    assert job.stats["threadsDeleted"] == 9 and job.stats["threadsUpdated"] == 1
    assert job.stats["attachmentsDeleted"] == 1 and not pdf.exists()

    doc = source.load_thread(thread_id)
    assert [m["key"] for m in doc["messages"]] == [t1_key] and doc["messageCount"] == 1
    assert source.load_thread(statement_thread) is None
    assert client.get("/api/sources/mail/details-search", params={"sender": "facebookmail"}).json()["total"] == 0
    assert client.get("/api/sources/mail/skip-senders/remove").json()["messages"] == 0
    summary = next(s for s in client.get("/api/sources").json() if s["slug"] == "mail")
    assert summary["messages"] == 15 + 3 - 10

    # Unchecking and extracting again brings the emails back, the reply into its old conversation.
    client.put("/api/sources/mail/skip-senders", json={"rules": []})
    again = Job("extract", source.slug, tmp_path / "logs")
    Extractor(source, again).run([tmp_path / "t.mbox"])
    assert again.stats["messagesNew"] == 2
    assert [m["key"] for m in source.load_thread(thread_id)["messages"]] == [t1_key, t2_key]
    assert source.attachment_file(pdf_sha) is not None


def test_remove_endpoint_runs_as_host_only_job(mail, app):  # noqa: F811
    client, _ = mail
    client.put("/api/sources/mail/skip-senders", json={"rules": [{"pattern": "news@shop.example", "enabled": True}]})
    started = client.post("/api/sources/mail/skip-senders/remove").json()
    assert started["kind"] == "remove"
    for _ in range(100):
        job = client.get("/api/jobs/current").json()
        if job["status"] != "running":
            break
        time.sleep(0.05)
    assert job["status"] == "completed" and job["stats"]["messagesRemoved"] == 3
    with TestClient(app, client=("192.0.2.30", 5000)) as remote:
        from .test_api import _authorize
        _authorize(remote, client)
        assert remote.get("/api/sources/mail/skip-senders/remove").status_code == 403
        assert remote.post("/api/sources/mail/skip-senders/remove").status_code == 403


def test_matching_and_domains():
    f = SenderFilter([Rule("facebookmail.com", "domain", True), Rule("a@b.example", "address", True),
                      Rule("off.example", "domain", False)])
    assert f.match("Notification@FacebookMail.com") == "facebookmail.com"
    assert f.match("x@groups.facebookmail.com") == "facebookmail.com"
    assert f.match("x@notfacebookmail.com") is None
    assert f.match("a@b.example") == "a@b.example"
    assert f.match("x@off.example") is None
    assert registrable_domain("email.handandstone.com") == "handandstone.com"
    assert registrable_domain("mail.example.co.uk") == "example.co.uk"
    assert normalize_rule(" @Shop.Example ").pattern == "shop.example"
    assert normalize_rule("bad pattern") is None
