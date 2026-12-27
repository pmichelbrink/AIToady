from fastapi.testclient import TestClient

from app.extractor import content_hash
from app.jobs import Job
from app.reclean import needs_reclean, run_reclean
from app.store import set_meta

from .helpers import make_message
from .test_attachments import HOST, app, extract  # noqa: F401  (app is a fixture)
from .test_cleaner import GMAIL_FORWARD


def test_sources_cleaned_by_an_older_version_are_cleaned_again(app, tmp_path):  # noqa: F811
    with TestClient(app, client=HOST) as client:
        client.post("/api/sources", json={"name": "Mail"})
        from app import main
        source = main.app.state.store.get("mail")
        assert not needs_reclean(source)  # new sources start with the current cleaner
        extract(source, tmp_path, [
            make_message("<f@x>", "Fwd: Trip", GMAIL_FORWARD, sender="Ann <a@example.com>"),
            make_message("<p@x>", "Lunch", "Pizza?", sender="Bob <b@example.com>"),
        ])
        conn = source.connect()
        forward_thread = conn.execute("SELECT thread_id FROM message_meta WHERE subject = 'Fwd: Trip'").fetchone()[0]
        # Make it look like the old cleaner ran: forwarded text cut, older clean version.
        doc = source.load_thread(forward_thread)
        doc["messages"][0]["cleanText"] = "FYI, see below."
        source.save_thread(doc)
        conn.execute("UPDATE message_meta SET body = 'FYI, see below.' WHERE thread_id = ?", (forward_thread,))
        conn.execute("UPDATE threads SET content_hash = ? WHERE thread_id = ?", (content_hash(doc), forward_thread))
        conn.execute("UPDATE threads SET indexed_hash = content_hash")  # indexed with the old text
        set_meta(conn, "clean_version", "1")
        conn.commit()
        conn.close()
        assert needs_reclean(source)

        job = Job("clean", source.slug, tmp_path / "logs")
        run_reclean(job, [source])
        assert job.stats["threadsUpdated"] == 1 and job.stats["threadsDone"] == 2
        assert "The flight leaves at 9am." in source.load_thread(forward_thread)["messages"][0]["cleanText"]
        assert client.get("/api/sources/mail/details-search", params={"body": "flight"}).json()["total"] == 1
        summary = next(s for s in client.get("/api/sources").json() if s["slug"] == "mail")
        assert summary["pendingThreads"] == 1  # only the changed conversation needs indexing again
        assert not needs_reclean(source)
