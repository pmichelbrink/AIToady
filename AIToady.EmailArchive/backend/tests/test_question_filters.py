import asyncio
from datetime import date

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.question_filters import _parse_llm_reply, needs_llm, read_rules
from app.query import answer
from app.search import VectorCache
from app.store import set_meta

from .helpers import make_message
from .test_attachments import HOST, app, extract  # noqa: F401  (app is a fixture)

TODAY = date(2026, 5, 10)


def _read(question):
    found, rest = read_rules(question, TODAY)
    return found, needs_llm(rest, found, has_history=False)


def test_addresses_and_their_roles():
    found, llm = _read("How many emails do I have from pmichelbrink@gmail.com")
    assert found.sender == "pmichelbrink@gmail.com" and not found.recipients and not llm
    found, llm = _read("Emails I sent to Bob@X.com in 2019?")
    assert found.recipients == "bob@x.com" and (found.after, found.before) == ("2019-01-01", "2020-01-01")
    assert not llm
    found, _ = _read("anything with bob@x.com between 2018 and 2020")
    assert found.participant == "bob@x.com" and (found.after, found.before) == ("2018-01-01", "2021-01-01")
    found, llm = _read("How many orders from amazon.com since March 2021")
    assert found.sender == "amazon.com" and (found.after, found.before) == ("2021-03-01", "") and not llm


def test_dates():
    assert _read("receipts from last year")[0].after == "2025-01-01"
    found, _ = _read("what came in during December 2024")
    assert (found.after, found.before) == ("2024-12-01", "2025-01-01")
    found, _ = _read("bills before 2010")
    assert (found.after, found.before) == ("", "2010-01-01")
    assert "dated 2024-12-01 to 2024-12-31" in _read("in dec 2024")[0].describe()


def test_llm_runs_only_for_filters_the_rules_cannot_read():
    assert not _read("What did Bob say about the trip?")[1]
    assert not _read("When did we last talk about the contract renewal?")[1]
    assert _read("How many emails from my dentist?")[1]
    assert _read("How many emails do I have?")[1]
    assert _read("What did Sarah send last spring?")[1]
    found, rest = read_rules("How many emails from x@y.com this year?", TODAY)
    assert needs_llm(rest, found, has_history=True)  # follow-ups may refer to earlier filters


def test_llm_replies_are_validated():
    f = _parse_llm_reply('Sure! {"sender": "Jones", "after": "2025-03-01", "before": "not a date", "x": 1}')
    assert f.sender == "Jones" and f.after == "2025-03-01" and f.before == "" and f.origin == "llm"
    assert _parse_llm_reply("no json here") is None
    assert _parse_llm_reply('{"after": "2025-05-01", "before": "2025-01-01"}').before == ""


class FakeHub:
    def __init__(self, filter_reply='{"sender": ""}'):
        self.filter_reply = filter_reply
        self.filter_calls = 0
        self.prompts: list[str] = []

    async def embed(self, model, texts):
        return [[1.0, 0.0, 0.0, 0.0] for _ in texts]

    async def chat_stream(self, model, messages, num_ctx, quick=False, max_tokens=None):
        if messages[0]["content"].startswith("You turn a question"):
            self.filter_calls += 1
            reply = self.filter_reply
        else:
            self.prompts.append(messages[-1]["content"])
            reply = "ok"
        yield {"type": "token", "text": reply}


@pytest.fixture
def mail(app, tmp_path):  # noqa: F811
    with TestClient(app, client=HOST):
        from app import main
        main.app.state.store.create("Mail")
        source = main.app.state.store.get("mail")
        messages = [make_message(f"<p{i}@x>", f"Note {i}", f"Hello {i}", sender="P <pm@gmail.com>",
                                 date=f"Mon, {i + 1:02d} Jan 2024 10:00:00 +0000") for i in range(15)]
        messages += [make_message(f"<o{i}@x>", f"Other {i}", f"Hi {i}", sender="O <other@example.com>")
                     for i in range(5)]
        extract(source, tmp_path, messages)
        conn = source.connect()
        vector = np.asarray([1, 0, 0, 0], dtype=np.float32).tobytes()
        for r in conn.execute("SELECT thread_id, message_key, body FROM message_meta").fetchall():
            conn.execute("INSERT INTO chunks(thread_id, message_key, ordinal, text, embedding) VALUES (?, ?, 0, ?, ?)",
                         (r[0], r[1], r[2], vector))
        set_meta(conn, "embedding_model", "Fake::embed")
        conn.commit()
        conn.close()
        yield source


def _ask(source, hub, question):
    async def run():
        return [e async for e in answer(source, hub, VectorCache(), "Fake::chat", question, [], 8192, 3)]
    return asyncio.run(run())


def test_counts_come_from_the_database_not_the_sample(mail):
    hub = FakeHub()
    events = _ask(mail, hub, "How many emails do I have from pm@gmail.com?")
    assert hub.filter_calls == 0  # the address was read without the LLM
    assert events[0] == {"type": "filter", "description": 'from "pm@gmail.com"', "total": 15, "dropped": None}
    sources = next(e for e in events if e["type"] == "sources")["sources"]
    assert len(sources) == 3 and all(s["fromAddress"] == "pm@gmail.com" for s in sources)
    assert "15 emails in 15 conversations match" in hub.prompts[0]
    assert "only the most relevant" in hub.prompts[0]


def test_a_filter_guess_that_matches_nothing_is_dropped(mail):
    hub = FakeHub('{"sender": "dental"}')
    events = _ask(mail, hub, "How many emails from my dentist?")
    assert hub.filter_calls == 1
    assert events[0] == {"type": "filter", "description": "", "total": None, "dropped": 'from "dental"'}
    assert "Exact database count" not in hub.prompts[0]


def test_sums_over_a_filter_read_every_matching_email(mail):
    hub = FakeHub()
    events = _ask(mail, hub, "Sum all the order totals from pm@gmail.com")
    sources = next(e for e in events if e["type"] == "sources")["sources"]
    assert len(sources) == 15  # all of them, not the 3 most relevant
    assert all(p.startswith("These are emails") for p in hub.prompts)
    assert any(e["type"] == "progress" for e in events) and events[-1]["type"] == "done"
    assert "no order totals in the 15 emails" in "".join(e["text"] for e in events if e["type"] == "token")


def test_questions_without_filters_skip_the_extra_call(mail):
    hub = FakeHub()
    events = _ask(mail, hub, "What did they say hello about?")
    assert hub.filter_calls == 0 and events[0]["type"] == "sources"
