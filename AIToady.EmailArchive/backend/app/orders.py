"""Order totals worked out by code instead of by the model.

For questions like "sum all the order totals from DoorDash", the model only copies each order
it sees into a structured line (email number, merchant, order number, total, status). Python
then checks every amount appears in its email, merges emails about the same order, leaves out
cancelled orders and adds up the rest. The answer lists every order counted so it can be checked.
"""

import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime

SUM_CUE = re.compile(r"\b(sum|total|totals|add (?:up|together)|how much (?:did|have|do) (?:i|we)|spent|spend|"
                     r"spending|cost me|paid)\b", re.I)
ORDER_CUE = re.compile(r"\b(orders?|purchases?|receipts?|spent|spend|spending|paid|pay|charges?|charged|bills?|"
                       r"invoices?|payments?|bought|cost)\b", re.I)
SAME_ORDER_DAYS = 1
_CANCELLED = {"cancelled", "canceled", "refunded", "refund", "voided", "declined", "failed"}
_NUMBER = re.compile(r"-?\d[\d,]*(?:\.\d+)?")

EXTRACT_PROMPT = """These are emails {first} to {last} of {total}. The user asks: {question}

Do not answer yet. For every order, purchase or charge in these emails, write one line of JSON:
{{"email": 3, "merchant": "Joe's Pizza", "order": "A1B2C3", "total": 23.45, "currency": "USD", "status": "completed"}}
- "total" is the final amount charged for the whole order (with tax, fees and tip), copied exactly
  as a number from the email. Not a subtotal, an item price, a discount or a minimum order amount.
- "order" is the order, confirmation or invoice number, or "" if the email has none.
- "merchant" is the store or restaurant, or "" if the email does not say.
- "status" is "completed", "cancelled" or "refunded".
- Skip advertising and offers ("$5 off orders over $20"), receipts for other things the user did
  not ask about, and emails without an amount charged.
Write nothing but the JSON lines. If no email here has an order total, reply with exactly {none}.

Emails:

{emails}"""


def is_order_sum_question(question: str) -> bool:
    return bool(SUM_CUE.search(question) and ORDER_CUE.search(question))


@dataclass
class OrderLine:
    email: int                 # email number in the prompt, 1-based
    merchant: str
    order: str
    total: float
    currency: str
    status: str
    email_date: date | None
    sender: str
    verified: bool             # the amount appears in the email text


@dataclass
class Order:
    lines: list[OrderLine] = field(default_factory=list)

    @property
    def final(self) -> OrderLine:
        """The latest email about the order: a receipt after a tip change beats the confirmation."""
        return max(self.lines, key=lambda l: (l.email_date or date.min, l.email))

    @property
    def cancelled(self) -> bool:
        return any(l.status in _CANCELLED for l in self.lines)

    @property
    def merchant(self) -> str:
        return next((l.merchant for l in self.lines if l.merchant), "")

    @property
    def number(self) -> str:
        return next((l.order for l in self.lines if l.order), "")


def _to_amount(value) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return round(float(value), 2)
    if isinstance(value, str):
        match = _NUMBER.search(value.replace(" ", ""))
        if match:
            try:
                return round(float(match.group(0).replace(",", "")), 2)
            except ValueError:
                return None
    return None


def amount_in_text(amount: float, text: str) -> bool:
    """Whether the email shows this amount, written as 23.45, 1,234.56 or 1234.56."""
    for raw in _NUMBER.findall(text or ""):
        try:
            if abs(float(raw.replace(",", "")) - abs(amount)) < 0.005:
                return True
        except ValueError:
            continue
    return False


def _email_date(message: dict) -> date | None:
    try:
        return datetime.fromisoformat(message.get("date") or "").date()
    except ValueError:
        return None


def parse_lines(text: str, numbers: range, items: list[tuple[dict, dict]]) -> list[OrderLine]:
    """Order lines from the model's reply. Lines for emails outside this batch are dropped."""
    found = []
    for raw in re.findall(r"\{[^{}]*\}", text or ""):
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if not isinstance(data, dict):
            continue
        try:
            n = int(data.get("email"))
        except (TypeError, ValueError):
            continue
        total = _to_amount(data.get("total"))
        if n not in numbers or total is None or total <= 0:
            continue
        doc, message = items[n - 1]
        status = str(data.get("status") or "completed").strip().lower()
        found.append(OrderLine(
            email=n, merchant=str(data.get("merchant") or "").strip()[:80],
            order=re.sub(r"[^0-9a-z]", "", str(data.get("order") or "").lower())[:40],
            total=total, currency=(str(data.get("currency") or "USD").strip().upper()[:3] or "USD"),
            status=status, email_date=_email_date(message),
            sender=((message.get("from") or {}).get("address") or "").lower(),
            verified=amount_in_text(total, (message.get("subject") or "") + "\n" + (message.get("cleanText") or ""))))
    return found


def _same_merchant(a: str, b: str) -> bool:
    a, b = a.lower(), b.lower()
    return not a or not b or a in b or b in a


def _same_order(a: OrderLine, b: OrderLine) -> bool:
    if a.order and b.order and len(a.order) >= 3 and len(b.order) >= 3:
        return a.order == b.order
    if a.currency != b.currency or abs(a.total - b.total) >= 0.005 or a.sender != b.sender:
        return False
    if not _same_merchant(a.merchant, b.merchant):
        return False
    if a.email_date and b.email_date:
        return abs((a.email_date - b.email_date).days) <= SAME_ORDER_DAYS
    return False


def group_orders(lines: list[OrderLine]) -> list[Order]:
    orders: list[Order] = []
    for line in sorted(lines, key=lambda l: (l.email_date or date.min, l.email)):
        if any(l.email == line.email and abs(l.total - line.total) < 0.005 for o in orders for l in o.lines):
            continue  # the same order read twice from one email
        for order in orders:
            if any(_same_order(line, other) for other in order.lines):
                order.lines.append(line)
                break
        else:
            orders.append(Order([line]))
    return orders


def _money(amount: float, currency: str) -> str:
    return f"${amount:,.2f}" if currency == "USD" else f"{amount:,.2f} {currency}"


def _cite(order: Order) -> str:
    return "".join(f"[{n}]" for n in sorted({l.email for l in order.lines}))


def _row(i: int, order: Order) -> str:
    final = order.final
    when = final.email_date.isoformat() if final.email_date else ""
    other = sorted({l.total for l in order.lines if abs(l.total - final.total) >= 0.005})
    note = f" (other emails showed {', '.join(_money(t, final.currency) for t in other)})" if other else ""
    merchant = (order.merchant or final.sender).replace("|", "/")
    return (f"| {i} | {when} | {merchant} | {order.number or '—'} | {_money(final.total, final.currency)}{note} "
            f"| {_cite(order)} |")


def summarize(lines: list[OrderLine], total_emails: int) -> str:
    """The answer, as Markdown: the sum, every order counted, and what was left out and why."""
    orders = group_orders(lines)
    counted = [o for o in orders if not o.cancelled and o.final.verified]
    cancelled = [o for o in orders if o.cancelled]
    unverified = [o for o in orders if not o.cancelled and not o.final.verified]
    if not orders:
        return f"I found no order totals in the {total_emails} emails."

    sums: dict[str, float] = {}
    for o in counted:
        sums[o.final.currency] = sums.get(o.final.currency, 0.0) + o.final.total
    total_text = " + ".join(_money(v, c) for c, v in sums.items()) or _money(0, "USD")
    emails_used = len({l.email for o in orders for l in o.lines})
    out = [f"**Total: {total_text}** from {len(counted)} order{'s' if len(counted) != 1 else ''}, "
           f"found in {emails_used} of the {total_emails} emails. The sum was added up by code, not by the model.", ""]
    if counted:
        out += ["| # | Date | Merchant | Order | Total | Emails |", "|---|---|---|---|---|---|"]
        out += [_row(i, o) for i, o in enumerate(counted, 1)]
    merged = sum(len({l.email for l in o.lines}) - 1 for o in orders)
    if merged:
        out += ["", f"{merged} email{'s were' if merged != 1 else ' was'} about an order already listed "
                    "(same order number, or same sender, merchant and amount within a day) and counted once."]
    if cancelled:
        out += ["", "**Not counted, cancelled or refunded:** " + "; ".join(
            f"{o.merchant or o.final.sender} {_money(o.final.total, o.final.currency)} {_cite(o)}" for o in cancelled)]
    if unverified:
        out += ["", "**Not counted, amount not found in the email text** (please check): " + "; ".join(
            f"{o.merchant or o.final.sender} {_money(o.final.total, o.final.currency)} {_cite(o)}" for o in unverified)]
    return "\n".join(out)
