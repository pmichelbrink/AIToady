import pytest
from fastapi.testclient import TestClient

from app.details import SNIPPET_END, SNIPPET_START, fts_match

from .helpers import make_message
from .test_attachments import HOST, app, extract  # noqa: F401  (app is a fixture)


@pytest.fixture
def mail(app, tmp_path):  # noqa: F811
    with TestClient(app, client=HOST) as client:
        client.post("/api/sources", json={"name": "Mail"})
        from app import main
        source = main.app.state.store.get("mail")
        extract(source, tmp_path, [
            make_message("<1@x>", "Lease renewal", "The landlord offered a renewal at $14.50 per foot.",
                         sender="Dana Ruiz <dana@contoso.com>", to="Pat Lee <pat@contoso.com>",
                         date="Tue, 02 Jan 2024 23:30:00 -0700"),          # 2024-01-03 06:30 UTC
            make_message("<2@x>", "Re: Lease renewal", "Let's counter. Invoices are attached.",
                         sender="Pat Lee <pat@contoso.com>", to="Dana Ruiz <dana@contoso.com>",
                         date="Wed, 03 Jan 2024 10:00:00 +0000", in_reply_to="<1@x>",
                         attachment=("terms.pdf", b"%PDF terms")),
            make_message("<3@x>", "Picnic", "The picnic is at Riverside Park.",
                         sender="Dana Ruiz <dana@contoso.com>", to="All <all@contoso.com>",
                         date="Mon, 06 May 2024 09:00:00 +0000"),
        ])
        yield client


def search(client, **params):
    response = client.get("/api/sources/mail/details-search", params=params)
    assert response.status_code == 200, response.text
    return response.json()


def subjects(data):
    return [r["subject"] for r in data["results"]]


def test_no_filters_lists_newest_first_and_can_reverse(mail):
    assert subjects(search(mail)) == ["Picnic", "Re: Lease renewal", "Lease renewal"]
    assert subjects(search(mail, order="asc")) == ["Lease renewal", "Re: Lease renewal", "Picnic"]


def test_sort_by_each_column(mail):
    # "Re:" is ignored, so the reply sorts with its original (ties: newest first).
    assert subjects(search(mail, sort="subject", order="asc")) == ["Re: Lease renewal", "Lease renewal", "Picnic"]
    assert subjects(search(mail, sort="subject", order="desc")) == ["Picnic", "Re: Lease renewal", "Lease renewal"]
    # Same sender: ties fall back to newest first.
    assert subjects(search(mail, sort="from", order="asc")) == ["Picnic", "Lease renewal", "Re: Lease renewal"]
    assert subjects(search(mail, sort="to", order="asc")) == ["Picnic", "Re: Lease renewal", "Lease renewal"]
    assert subjects(search(mail, sort="attachments", order="desc"))[0] == "Re: Lease renewal"
    assert mail.get("/api/sources/mail/details-search", params={"sort": "body"}).status_code == 400
    assert mail.get("/api/sources/mail/details-search", params={"order": "up"}).status_code == 400


def test_empty_values_sort_last(mail, tmp_path):
    from app import main
    extract(main.app.state.store.get("mail"), tmp_path, [make_message("<4@x>", "", "No subject here.")], name="b.mbox")
    assert subjects(search(mail, sort="subject", order="asc"))[-1] == ""
    assert subjects(search(mail, sort="subject", order="desc"))[-1] == ""


def test_sender_recipient_subject_filters_combine(mail):
    assert subjects(search(mail, sender="dana@")) == ["Picnic", "Lease renewal"]
    assert subjects(search(mail, sender="pat lee")) == ["Re: Lease renewal"]
    assert subjects(search(mail, recipients="all@contoso")) == ["Picnic"]
    assert subjects(search(mail, subject="lease")) == ["Re: Lease renewal", "Lease renewal"]
    assert subjects(search(mail, sender="dana", subject="lease")) == ["Lease renewal"]


def test_body_search_uses_whole_words_stemming_and_phrases(mail):
    data = search(mail, body="invoice")  # matches "Invoices"
    assert subjects(data) == ["Re: Lease renewal"]
    assert f"{SNIPPET_START}Invoices{SNIPPET_END}" in data["results"][0]["snippet"]
    assert subjects(search(mail, body='"riverside park"')) == ["Picnic"]
    assert subjects(search(mail, body='"park riverside"')) == []
    assert subjects(search(mail, body="landlord renewal")) == ["Lease renewal"]  # both words required
    assert search(mail, body="!!!")["total"] == 0


def test_date_range_compares_in_utc(mail):
    # The first message was sent at 23:30 on Jan 2 in -07:00, which is Jan 3 in UTC.
    jan3 = search(mail, after="2024-01-03T00:00:00Z", before="2024-01-04T00:00:00Z")
    assert subjects(jan3) == ["Re: Lease renewal", "Lease renewal"]
    assert subjects(search(mail, after="2024-02-01T00:00:00Z")) == ["Picnic"]
    assert subjects(search(mail, before="2024-01-03T07:00:00Z")) == ["Lease renewal"]
    response = mail.get("/api/sources/mail/details-search", params={"after": "not a date"})
    assert response.status_code == 400


def test_has_attachments_and_attachment_details(mail):
    data = search(mail, hasAttachments=True)
    assert subjects(data) == ["Re: Lease renewal"]
    assert [a["filename"] for a in data["results"][0]["attachments"]] == ["terms.pdf"]
    assert data["results"][0]["attachments"][0]["matched"] is False  # no attachment filter given


def test_paging(mail):
    first = search(mail, limit=2)
    second = search(mail, limit=2, offset=2)
    assert first["total"] == second["total"] == 3
    assert subjects(first) + subjects(second) == ["Picnic", "Re: Lease renewal", "Lease renewal"]


def test_sort_key_ignores_case_leading_symbols_emoji_and_reply_prefixes():
    from app.subjects import sort_key
    assert sort_key("  Win a  2014   $10k ") == "win a 2014 $10k"
    assert sort_key('"YETI Backpack"@example.com') == 'yeti backpack"@example.com'
    assert sort_key("#Lowe's.Winner") == "lowe's.winner"
    assert sort_key("\U0001f9b7 Oops! Did You Forget?") == "oops! did you forget?"
    assert sort_key("RE: Fwd: Budget", strip_reply_prefix=True) == "budget"
    assert sort_key("Re: Budget") == "re: budget"
    assert sort_key(None) == ""


def test_old_indexes_are_upgraded(mail):
    """A database built before the sort columns existed is migrated and re-indexed."""
    from app import main
    from app.details import INDEX_META_KEY
    source = main.app.state.store.get("mail")
    conn = source.connect()
    conn.execute("UPDATE message_meta SET subject_sort = NULL")
    conn.execute("UPDATE meta SET value = '1' WHERE key = ?", (INDEX_META_KEY,))
    conn.commit()
    conn.close()
    assert subjects(search(mail, sort="subject", order="asc")) == ["Re: Lease renewal", "Lease renewal", "Picnic"]


def test_fts_match():
    assert fts_match('lease "riverside park" e-mail') == '"lease" AND "riverside park" AND "e mail"'
    assert fts_match("   ") is None
    assert fts_match('OR NOT "') == '"OR" AND "NOT"'  # operators are treated as plain words
