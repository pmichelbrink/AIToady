import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from app.llm import LLMError, prompt_char_budget
from app.results_query import NONE_REPLY, answer_results, email_text

from .helpers import make_message
from .test_attachments import HOST, app, extract  # noqa: F401  (app is a fixture)


class FakeHub:
    """Records prompts. Extraction prompts get one note per email that mentions an order.

    max_prompt_chars simulates a model that rejects prompts that are too long.
    """

    def __init__(self, max_prompt_chars: int | None = None):
        self.prompts: list[str] = []
        self.calls: list[dict] = []
        self.max_prompt_chars = max_prompt_chars

    async def close(self):
        pass

    async def chat_stream(self, model, messages, num_ctx, quick=False, max_tokens=None):
        prompt = messages[-1]["content"]
        if self.max_prompt_chars and len(prompt) > self.max_prompt_chars:
            raise LLMError("Ollama returned 400: the prompt is longer than the context length")
        self.prompts.append(prompt)
        self.calls.append({"quick": quick, "max_tokens": max_tokens})
        if prompt.startswith("These are emails"):
            notes = [line for line in prompt.split("\n") if line.startswith("Subject: Order")]
            reply = "\n".join(f"- {n}" for n in notes) or NONE_REPLY
        elif prompt.startswith("Combine"):
            reply = prompt
        else:
            reply = "Total: $30.00 [1][3]"
        yield {"type": "thinking"}
        for word in reply.split(" "):
            yield {"type": "token", "text": word + " "}


def _messages():
    return [
        make_message("<o1@shop>", "Order 1001 confirmed", "Total $10.00", date="Mon, 01 Jan 2024 10:00:00 +0000"),
        make_message("<n1@x>", "Lunch", "Pizza? " + "x" * 3000, date="Tue, 02 Jan 2024 10:00:00 +0000"),
        make_message("<o2@shop>", "Order 1002 confirmed", "Total $20.00", date="Wed, 03 Jan 2024 10:00:00 +0000"),
        make_message("<o3@shop>", "Order 1001 delivered", "Total $10.00", date="Thu, 04 Jan 2024 10:00:00 +0000"),
    ]


@pytest.fixture
def mail(app, tmp_path):  # noqa: F811
    with TestClient(app, client=HOST) as client:
        client.post("/api/sources", json={"name": "Mail"})
        from app import main
        source = main.app.state.store.get("mail")
        extract(source, tmp_path, _messages())
        rows = client.get("/api/sources/mail/details-search", params={"order": "asc"}).json()["results"]
        refs = [(r["threadId"], r["messageKey"]) for r in rows]
        yield client, source, refs, main


async def _collect(stream):
    return [event async for event in stream]


def test_small_sets_are_answered_in_one_pass(mail):
    _, source, refs, _ = mail
    hub = FakeHub()
    events = asyncio.run(_collect(answer_results(source, hub, "m", "List the order numbers", refs, num_ctx=32000)))
    assert len(hub.prompts) == 1
    prompt = hub.prompts[0]
    assert prompt.startswith("Emails:") and prompt.endswith("Question: List the order numbers")
    # Emails are numbered in the order given.
    assert prompt.index("[1]\nSubject: Order 1001 confirmed") < prompt.index("[4]\nSubject: Order 1001 delivered")
    assert "".join(e["text"] for e in events if e["type"] == "token").strip() == "Total: $30.00 [1][3]"
    assert events[-1] == {"type": "done", "emails": 4, "passes": 1}


def test_large_sets_are_read_in_batches_then_answered_from_notes(mail):
    _, source, refs, _ = mail
    hub = FakeHub()
    # A tiny context window forces several batches.
    events = asyncio.run(_collect(answer_results(source, hub, "m", "List the order numbers", refs, num_ctx=1000)))
    extract_prompts = [p for p in hub.prompts if p.startswith("These are emails")]
    assert len(extract_prompts) >= 2
    final = hub.prompts[-1]
    assert final.startswith("Notes taken from 4 emails")
    # Notes from every batch reach the final prompt; the irrelevant email's NONE does not.
    assert "Order 1001 confirmed" in final and "Order 1002 confirmed" in final and "Order 1001 delivered" in final
    assert NONE_REPLY not in final
    progress = [e for e in events if e["type"] == "progress"]
    assert progress[0]["message"].startswith("Reading emails 1")
    assert progress[-1]["message"] == "Writing the answer"
    assert events[-1]["passes"] == len(extract_prompts)
    # Note-taking keeps reasoning short and capped; the final answer may think freely.
    assert all(c["quick"] and c["max_tokens"] for c in hub.calls[:-1])
    assert hub.calls[-1]["quick"] is False


def test_prompts_rejected_as_too_long_are_retried_in_smaller_batches(mail):
    _, source, refs, _ = mail
    # Everything fits by the estimate, but the "model" rejects anything over 2,500 characters.
    hub = FakeHub(max_prompt_chars=2500)
    events = asyncio.run(_collect(answer_results(source, hub, "m", "List the order numbers", refs, num_ctx=32000)))
    assert events[-1]["type"] == "done"
    assert all(len(p) <= 2500 for p in hub.prompts)
    final = hub.prompts[-1]
    assert final.startswith("Notes taken from 4 emails")
    assert "Order 1002 confirmed" in final


def test_links_are_removed_from_email_text():
    doc = {"subject": "Order", "messages": []}
    message = {"key": "k", "subject": "Order", "from": {"name": "Shop", "address": "s@x"}, "date": "2024-01-01",
               "cleanText": "Track it: https://track.example.com/a/very/long/path?id=123&x=y\n\n\n\nTotal $5"}
    text = email_text(doc, message)
    assert "https://" not in text and "Track it: [link]" in text
    assert "\n\n\n" not in text


def test_original_text_keeps_quotes_and_signatures():
    doc = {"subject": "Re: Plan", "messages": []}
    message = {"key": "k", "subject": "Re: Plan", "from": {"name": "Ann", "address": "a@x"}, "date": "2024-01-01",
               "cleanText": "Sounds good.", "signature": "Ann\nSales",
               "bodyText": "Sounds good.\n\nAnn\nSales\n\n> Shall we meet Friday?"}
    assert "Shall we meet" not in email_text(doc, message)
    full = email_text(doc, message, original=True)
    assert "> Shall we meet Friday?" in full and "Sales" in full
    html_only = {**message, "bodyText": None}
    assert email_text(doc, html_only, original=True).endswith("Sounds good.\n\nAnn\nSales")


def test_original_text_of_html_only_forwards_keeps_the_forwarded_message():
    doc = {"subject": "Fwd: Trip", "messages": []}
    html = ("<div>FYI</div><div>---------- Forwarded message ---------<br>From: Carol &lt;c@x.com&gt;<br>"
            "Date: Mon, Jan 1, 2024<br>Subject: Trip<br>To: Ann &lt;a@x&gt;</div><div>The flight leaves at 9am.</div>")
    message = {"key": "k", "subject": "Fwd: Trip", "from": {"name": "Ann", "address": "a@x"}, "date": "2024-01-02",
               "cleanText": "FYI", "bodyText": None, "bodyHtml": html}
    assert "flight leaves" not in email_text(doc, message)
    assert "The flight leaves at 9am." in email_text(doc, message, original=True)


def test_emails_forwarded_as_attachments_are_read_in_original_mode(app, tmp_path):  # noqa: F811
    inner = make_message("<in@x>", "Trip plan", "The flight leaves at 9am.", sender="Carol <c@x.com>")
    nested = make_message("<deep@x>", "Hotel", "Check-in is at 3pm.", sender="Hotel <h@x.com>")
    inner.add_attachment(nested)
    outer = make_message("<out@x>", "Fwd: Trip plan", "See the attached email.", sender="Ann <a@x.com>")
    outer.add_attachment(inner)
    with TestClient(app, client=HOST) as client:
        client.post("/api/sources", json={"name": "Mail"})
        from app import main
        source = main.app.state.store.get("mail")
        extract(source, tmp_path, [outer])
        rows = client.get("/api/sources/mail/details-search").json()["results"]
        refs = [(rows[0]["threadId"], rows[0]["messageKey"])]

        hub = FakeHub()
        asyncio.run(_collect(answer_results(source, hub, "m", "Summarize this email", refs, 32000, original=True)))
        prompt = hub.prompts[0]
        assert "Forwarded message (attached)" in prompt and "From: Carol <c@x.com>" in prompt
        assert "The flight leaves at 9am." in prompt and "Check-in is at 3pm." in prompt

        hub = FakeHub()  # the cleaned text, used everywhere else, still leaves attachments out
        asyncio.run(_collect(answer_results(source, hub, "m", "Summarize this email", refs, 32000)))
        assert "flight leaves" not in hub.prompts[0]


def test_endpoint_can_use_the_original_text(mail):
    client, _, refs, main = mail
    hub = main.app.state.hub = FakeHub()
    body = {"model": "m", "question": "Summarize this email", "messages": [
        {"threadId": refs[1][0], "messageKey": refs[1][1]}], "original": True}
    with client.stream("POST", "/api/sources/mail/ask-results", json=body) as response:
        events = [json.loads(line) for line in response.iter_lines() if line]
    assert events[-1]["type"] == "done" and "Pizza?" in hub.prompts[0]


def test_follow_up_questions_get_the_earlier_turns(mail):
    client, _, refs, main = mail

    class Recorder(FakeHub):
        def __init__(self):
            super().__init__()
            self.messages = []

        async def chat_stream(self, model, messages, num_ctx, quick=False, max_tokens=None):
            self.messages.append(messages)
            async for event in super().chat_stream(model, messages, num_ctx, quick, max_tokens):
                yield event

    hub = main.app.state.hub = Recorder()
    history = [{"role": "user", "content": "Summarize this email"},
               {"role": "assistant", "content": "Bob asks about pizza."},
               {"role": "system", "content": "ignored"}]
    body = {"model": "m", "question": "Who asked?", "original": True, "history": history,
            "messages": [{"threadId": refs[1][0], "messageKey": refs[1][1]}]}
    with client.stream("POST", "/api/sources/mail/ask-results", json=body) as response:
        events = [json.loads(line) for line in response.iter_lines() if line]
    assert events[-1]["type"] == "done"
    sent = hub.messages[0]
    assert [m["role"] for m in sent] == ["system", "user", "assistant", "user"]
    assert sent[2]["content"] == "Bob asks about pizza."
    assert sent[-1]["content"].endswith("Question: Who asked?") and "Pizza?" in sent[-1]["content"]


def test_prompt_budget_leaves_room_for_the_reply():
    # Under half the window, at a conservative 2.5 characters per token.
    assert prompt_char_budget(16384) < 16384 * 0.5 * 2.5


def test_endpoint_streams_and_validates(mail):
    client, _, refs, main = mail
    main.app.state.hub = FakeHub()
    body = {"model": "m", "question": "List the order numbers",
            "messages": [{"threadId": t, "messageKey": k} for t, k in refs]}
    with client.stream("POST", "/api/sources/mail/ask-results", json=body) as response:
        events = [json.loads(line) for line in response.iter_lines() if line]
    assert events[0]["type"] == "progress"
    assert events[-1]["type"] == "done"

    missing = {"model": "m", "question": "q", "messages": [{"threadId": "0" * 16, "messageKey": "nope"}]}
    with client.stream("POST", "/api/sources/mail/ask-results", json=missing) as response:
        events = [json.loads(line) for line in response.iter_lines() if line]
    assert events == [{"type": "error", "message": "None of the listed emails could be found."}]

    assert client.post("/api/sources/mail/ask-results", json={**body, "messages": []}).status_code == 422
    too_many = {**body, "messages": body["messages"] * 200}
    assert client.post("/api/sources/mail/ask-results", json=too_many).status_code == 422
