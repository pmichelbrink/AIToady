import asyncio
import json
import re
from datetime import date

import pytest
from fastapi.testclient import TestClient

from app.orders import OrderLine, amount_in_text, is_order_sum_question, parse_lines, summarize
from app.question_filters import needs_every_email
from app.results_query import answer_results

from .helpers import make_message
from .test_attachments import HOST, app, extract  # noqa: F401  (app is a fixture)


def _line(email, total, order="", merchant="Pizza Place", day=1, status="completed", verified=True,
          sender="no-reply@doordash.com"):
    return OrderLine(email, merchant, order, total, "USD", status, date(2024, 1, day), sender, verified)


def test_which_questions_sum_orders_or_need_every_email():
    assert is_order_sum_question("sum all the order totals from DoorDash")
    assert is_order_sum_question("How much did I spend at Amazon in 2023?")
    assert not is_order_sum_question("How many orders did I place?")
    assert not is_order_sum_question("What did Bob say about the trip?")
    assert needs_every_email("sum all the order totals from DoorDash")
    assert needs_every_email("List all the flights I booked")
    assert not needs_every_email("How many emails in total from bob@x.com?")  # the exact count answers it
    assert not needs_every_email("When is the dentist appointment?")


def test_amounts_must_appear_in_the_email():
    assert amount_in_text(1234.5, "Total charged: $1,234.50")
    assert amount_in_text(23.45, "Order total 23.45 USD")
    assert not amount_in_text(23.46, "Order total $23.45")


def test_code_merges_duplicates_skips_cancelled_and_adds_up():
    lines = [
        _line(1, 25.10, order="A100", day=1),                 # confirmation
        _line(2, 27.60, order="A100", day=1),                 # receipt after a tip change: this total wins
        _line(3, 18.00, day=3),                               # no order number
        _line(4, 18.00, day=3),                               # same sender, merchant, amount, day: same order
        _line(5, 18.00, day=10),                              # same amount a week later: a new order
        _line(6, 40.00, order="B200", day=12),
        _line(7, 40.00, order="B200", day=12, status="cancelled"),
        _line(8, 99.99, day=15, verified=False),              # amount not in the email
    ]
    text = summarize(lines, total_emails=10)
    assert text.startswith("**Total: $63.60** from 3 orders")   # 27.60 + 18.00 + 18.00
    assert "[1][2]" in text and "[3][4]" in text and "[5]" in text
    assert "other emails showed $25.10" in text
    assert "cancelled or refunded:** Pizza Place $40.00 [6][7]" in text
    assert "amount not found in the email text** (please check): Pizza Place $99.99 [8]" in text


def test_model_replies_are_parsed_and_checked():
    items = [({"threadId": "t"}, {"key": "k1", "date": "2024-01-02T12:00:00+00:00", "subject": "Your order",
                                  "from": {"address": "no-reply@doordash.com"}, "cleanText": "Total: $31.25"}),
             ({"threadId": "t"}, {"key": "k2", "date": "2024-01-05T12:00:00+00:00", "subject": "Offer",
                                  "from": {"address": "no-reply@doordash.com"}, "cleanText": "$5 off"})]
    reply = ('Here you go:\n{"email": 1, "merchant": "Thai Spot", "order": "#AB-12", "total": "$31.25", '
             '"status": "completed"}\n{"email": 2, "total": 12.00}\n{"email": 9, "total": 5}\nnot json')
    lines = parse_lines(reply, range(1, 3), items)
    assert [(l.email, l.total, l.order, l.verified) for l in lines] == [(1, 31.25, "ab12", True),
                                                                        (2, 12.0, "", False)]
    assert lines[0].email_date == date(2024, 1, 2) and lines[0].merchant == "Thai Spot"


class OrderHub:
    """Copies "Order N" and "Total $X" from every email in the prompt into a JSON line."""

    def __init__(self):
        self.prompts = []

    async def chat_stream(self, model, messages, num_ctx, quick=False, max_tokens=None):
        prompt = messages[-1]["content"]
        self.prompts.append(prompt)
        lines = []
        for n, body in re.findall(r"\[(\d+)\]\n(.*?)(?=\n---\n|\Z)", prompt, re.S):
            order, total = re.search(r"Order (\d+)", body), re.search(r"Total \$([\d.]+)", body)
            if order and total:
                status = "cancelled" if "cancelled" in body else "completed"
                lines.append(json.dumps({"email": int(n), "merchant": "Shop", "order": order[1],
                                         "total": float(total[1]), "status": status}))
        yield {"type": "token", "text": "\n".join(lines) or "NONE"}


@pytest.fixture
def mail(app, tmp_path):  # noqa: F811
    with TestClient(app, client=HOST) as client:
        client.post("/api/sources", json={"name": "Mail"})
        from app import main
        source = main.app.state.store.get("mail")
        messages = []
        for i in range(100):  # 100 orders, each with a confirmation and a delivery email
            day = f"{i % 28 + 1:02d} {['Jan', 'Feb', 'Mar', 'Apr'][i // 28]} 2024"
            for kind in ("confirmed", "delivered"):
                messages.append(make_message(f"<{kind}{i}@shop>", f"Order {5000 + i} {kind}",
                                             f"Thanks! Total ${10 + i}.25", sender="Shop <orders@shop.example>",
                                             date=f"Mon, {day} 10:00:00 +0000"))
        messages.append(make_message("<promo@shop>", "Deal", "Get $5 off orders over $20",
                                     sender="Shop <orders@shop.example>"))
        messages.append(make_message("<c1@shop>", "Order 9999 cancelled", "Total $500.00 was cancelled",
                                     sender="Shop <orders@shop.example>"))
        extract(source, tmp_path, messages)
        rows, offset = [], 0
        while True:
            page = client.get("/api/sources/mail/details-search",
                              params={"order": "asc", "limit": 200, "offset": offset}).json()["results"]
            rows += page
            offset += len(page)
            if len(page) < 200:
                break
        yield source, [(r["threadId"], r["messageKey"]) for r in rows]


def test_a_hundred_orders_are_all_found_and_summed_by_code(mail):
    source, refs = mail
    assert len(refs) == 202
    hub = OrderHub()

    async def run():
        return [e async for e in answer_results(source, hub, "m", "Sum all the order totals", refs, num_ctx=8192)]
    events = asyncio.run(run())
    text = "".join(e["text"] for e in events if e["type"] == "token")
    expected = sum(10 + i + 0.25 for i in range(100))  # each order once, the cancelled one left out
    assert text.startswith(f"**Total: ${expected:,.2f}** from 100 orders")
    assert "100 emails were about an order already listed" in text
    assert "cancelled or refunded:** Shop $500.00" in text
    assert len(hub.prompts) > 1 and all(p.startswith("These are emails") for p in hub.prompts)
    assert events[-1]["type"] == "done" and events[-1]["emails"] == 202
