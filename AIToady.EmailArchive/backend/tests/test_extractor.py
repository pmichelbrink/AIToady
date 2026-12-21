import json
from pathlib import Path

import pytest

from app.extractor import Extractor
from app.jobs import Job
from app.store import SourceStore

from .helpers import make_message, write_mbox

SIG = "Alice Example\nProduct Lead | Example Corp\n+1 555 0100"


@pytest.fixture
def source(tmp_path: Path):
    return SourceStore(tmp_path / "data").create("Test Mail")


def run(source, tmp_path: Path, paths: list[Path]) -> Job:
    job = Job("extract", source.slug, tmp_path / "logs")
    Extractor(source, job).run(paths)
    job._finish("completed")
    return job


def threads(source) -> list[dict]:
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(source.threads_dir.rglob("*.json"))]


def test_replies_share_one_file_and_reruns_do_not_duplicate(source, tmp_path):
    parent = make_message("<p1@example.com>", "Quarterly plan", "Draft attached.\nFrom now on we plan weekly.",
                          attachment=("plan.pdf", b"%PDF-1.4 plan"))
    reply = make_message("<r1@example.com>", "Re: Quarterly plan",
                         "Looks good.\n\nOn Mon, Jan 1, 2024 at 10:00 AM Alice wrote:\n> Draft attached.",
                         sender="Bob <bob@example.com>", to="Alice <alice@example.com>",
                         date="Mon, 01 Jan 2024 12:00:00 +0000",
                         in_reply_to="<p1@example.com>", references="<p1@example.com>")
    other = make_message("<o1@example.com>", "Lunch", "Pizza?", date="Tue, 02 Jan 2024 09:00:00 +0000")
    archive = write_mbox(tmp_path / "first.mbox", [reply, parent, other])  # reply before its parent

    job = run(source, tmp_path, [archive])
    assert job.stats["messagesNew"] == 3
    docs = threads(source)
    assert sorted(d["messageCount"] for d in docs) == [1, 2]
    plan = next(d for d in docs if d["messageCount"] == 2)
    assert [m["key"] for m in plan["messages"]] == ["p1@example.com", "r1@example.com"]
    assert plan["messages"][0]["cleanText"] == "Draft attached.\nFrom now on we plan weekly."  # ">From" un-escaped
    assert plan["messages"][1]["cleanText"] == "Looks good."
    att = plan["messages"][0]["attachments"][0]
    assert att["filename"] == "plan.pdf"
    assert (source.root / att["path"]).read_bytes() == b"%PDF-1.4 plan"

    job = run(source, tmp_path, [archive])
    assert job.stats["messagesNew"] == 0
    assert job.stats["duplicates"] == 3
    assert len(threads(source)) == 2


def test_new_reply_in_later_archive_updates_existing_file(source, tmp_path):
    parent = make_message("<p2@example.com>", "Trip", "Flights booked.")
    run(source, tmp_path, [write_mbox(tmp_path / "a.mbox", [parent])])
    before = threads(source)
    assert len(before) == 1

    reply = make_message("<r2@example.com>", "RE: Trip", "Great, thanks!", sender="Bob <bob@example.com>",
                         date="Wed, 03 Jan 2024 08:00:00 +0000", in_reply_to="<p2@example.com>")
    job = run(source, tmp_path, [write_mbox(tmp_path / "b.mbox", [parent, reply])])
    after = threads(source)
    assert len(after) == 1
    assert after[0]["threadId"] == before[0]["threadId"]
    assert after[0]["messageCount"] == 2
    assert job.stats["threadsUpdated"] == 1
    assert job.stats["duplicates"] == 1


def test_subject_fallback_and_thread_merge(source, tmp_path):
    a = make_message("<a@example.com>", "Budget", "First.")
    # No references, but a reply subject with a shared participant: joins by subject.
    b = make_message("<b@example.com>", "Re: Budget", "Second.", sender="Bob <bob@example.com>",
                     to="Alice <alice@example.com>", date="Mon, 01 Jan 2024 11:00:00 +0000")
    # A separate conversation, later linked to the first one by a message referencing both.
    c = make_message("<c@example.com>", "Numbers", "Third.", date="Mon, 01 Jan 2024 12:00:00 +0000")
    d = make_message("<d@example.com>", "Re: Numbers", "Fourth.", date="Mon, 01 Jan 2024 13:00:00 +0000",
                     references="<a@example.com> <c@example.com>")
    job = run(source, tmp_path, [write_mbox(tmp_path / "m.mbox", [a, b, c, d])])
    docs = threads(source)
    assert len(docs) == 1
    assert docs[0]["messageCount"] == 4
    assert job.stats["threadsMerged"] == 1


def test_learned_signatures_are_stripped_after_refinement(source, tmp_path):
    msgs = [make_message(f"<s{i}@example.com>", f"Topic {i}", f"Message number {i}.\n\n{SIG}",
                         date=f"Mon, 0{i + 1} Jan 2024 10:00:00 +0000") for i in range(4)]
    run(source, tmp_path, [write_mbox(tmp_path / "s.mbox", msgs)])
    for doc in threads(source):
        m = doc["messages"][0]
        assert m["cleanText"].startswith("Message number")
        assert "Product Lead" not in m["cleanText"]
        assert "Product Lead" in m["signature"]
        assert "Product Lead" in m["bodyText"]  # the original is preserved for import


def test_missing_message_id_and_gmail_labels(source, tmp_path):
    m1 = make_message("", "No id", "Body text", labels="Inbox")
    m2 = make_message("", "No id", "Body text", labels="Important")  # same message, another label export
    job = run(source, tmp_path, [write_mbox(tmp_path / "inbox.mbox", [m1]),
                                 write_mbox(tmp_path / "important.mbox", [m2])])
    assert job.stats["messagesNew"] == 1
    doc = threads(source)[0]
    assert doc["messages"][0]["key"].startswith("sha:")
    assert doc["messages"][0]["labels"] == ["Important", "Inbox"]
