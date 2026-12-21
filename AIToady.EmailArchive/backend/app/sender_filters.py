"""Senders to skip during extraction, and suggestions for which senders to skip.

Rules are kept per source in <source>/skip_senders.json. A rule is a full address
("notification@facebookmail.com") or a domain ("facebookmail.com", which also covers its
subdomains). Only enabled rules are applied.

Suggestions come from the source's details index: senders the user never wrote to that send
bulk mail (unsubscribe or bulk headers), use machine addresses (noreply@, notification@...),
or are social networks. Related addresses on one company domain are grouped into a domain rule.
"""

import json
import re
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field

from .store import Source, write_atomic

RULES_FILE = "skip_senders.json"
MIN_MESSAGES = 3
MAX_SUGGESTIONS = 300

_ADDRESS_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_DOMAIN_RE = re.compile(r"^(?=.{3,253}$)([a-z0-9-]+\.)+[a-z]{2,}$")
_AUTOMATED_LOCAL = re.compile(
    r"(^|[._+-])(no-?reply|do-?not-?reply|donotreply|notifications?|notify|alerts?|updates?|news(letters?)?|"
    r"marketing|promo(tions?)?|offers?|deals|digest|mailer(-daemon)?|bounces?|automated|auto|system|"
    r"info|hello|team|email|mail|messages?|announcements?|friendupdates|account|accounts)([._+-]|$)", re.I)
_RECIPIENT_ADDR = re.compile(r"<([^<>\s]+@[^<>\s]+)>|([^\s,<>]+@[^\s,<>]+)")

SOCIAL_DOMAINS = {
    "facebookmail.com", "facebook.com", "instagram.com", "linkedin.com", "twitter.com", "x.com", "pinterest.com",
    "nextdoor.com", "tiktok.com", "youtube.com", "reddit.com", "redditmail.com", "quora.com", "snapchat.com",
    "tumblr.com", "myspace.com", "classmates.com", "meetup.com", "goodreads.com", "strava.com",
}
# Mailbox providers: many unrelated people share these domains, so never suggest the whole domain.
FREEMAIL_DOMAINS = {
    "gmail.com", "googlemail.com", "yahoo.com", "ymail.com", "rocketmail.com", "hotmail.com", "outlook.com",
    "live.com", "msn.com", "aol.com", "icloud.com", "me.com", "mac.com", "comcast.net", "sbcglobal.net",
    "att.net", "verizon.net", "cox.net", "charter.net", "earthlink.net", "protonmail.com", "proton.me",
    "gmx.com", "mail.com", "zoho.com", "yandex.com", "qq.com",
}
_SECOND_LEVEL = {"co", "com", "org", "net", "gov", "edu", "ac", "or", "ne"}


def registrable_domain(domain: str) -> str:
    """"email.handandstone.com" -> "handandstone.com"; "mail.example.co.uk" -> "example.co.uk"."""
    labels = domain.lower().strip(".").split(".")
    if len(labels) >= 3 and len(labels[-1]) == 2 and labels[-2] in _SECOND_LEVEL:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


# Rules ------------------------------------------------------------------------------------------

@dataclass
class Rule:
    pattern: str
    kind: str            # "address" or "domain"
    enabled: bool = False
    manual: bool = False  # added by the user rather than suggested

    def matches(self, address: str) -> bool:
        address = address.lower()
        if self.kind == "address":
            return address == self.pattern
        domain = address.rpartition("@")[2]
        return domain == self.pattern or domain.endswith("." + self.pattern)


def normalize_rule(pattern: str) -> Rule | None:
    value = pattern.strip().lower().lstrip("@")
    if _ADDRESS_RE.match(value):
        return Rule(value, "address")
    if _DOMAIN_RE.match(value):
        return Rule(value, "domain")
    return None


def load_rules(source: Source) -> list[Rule]:
    path = source.root / RULES_FILE
    if not path.is_file():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    rules = []
    for item in data.get("rules", []):
        rule = normalize_rule(item.get("pattern", ""))
        if rule:
            rule.enabled = bool(item.get("enabled"))
            rule.manual = bool(item.get("manual"))
            rules.append(rule)
    return rules


def save_rules(source: Source, rules: list[Rule]) -> None:
    unique = {r.pattern: r for r in rules}
    payload = {"rules": [{"pattern": r.pattern, "kind": r.kind, "enabled": r.enabled, "manual": r.manual}
                         for r in unique.values()]}
    write_atomic(source.root / RULES_FILE, json.dumps(payload, indent=2).encode("utf-8"))


class SenderFilter:
    """The enabled rules, ready to test addresses during extraction."""

    def __init__(self, rules: list[Rule]):
        self.addresses = {r.pattern for r in rules if r.enabled and r.kind == "address"}
        self.domains = [r.pattern for r in rules if r.enabled and r.kind == "domain"]

    def __bool__(self) -> bool:
        return bool(self.addresses or self.domains)

    def match(self, address: str) -> str | None:
        """The rule that skips this sender, or None."""
        address = (address or "").lower()
        if not address:
            return None
        if address in self.addresses:
            return address
        domain = address.rpartition("@")[2]
        for d in self.domains:
            if domain == d or domain.endswith("." + d):
                return d
        return None


# Suggestions ------------------------------------------------------------------------------------

@dataclass
class SenderStats:
    address: str
    name: str = ""
    messages: int = 0
    bulk: int = 0
    last_date: str = ""
    subjects: list[str] = field(default_factory=list)


def _recipient_addresses(conn: sqlite3.Connection) -> set[str]:
    """Every address that appears as a recipient anywhere in the archive.

    A sender who also appears as a recipient is someone the user corresponds with, so they are
    never suggested. Newsletters and notification senders almost never appear as recipients.
    """
    counts: dict[str, int] = defaultdict(int)
    for (recipients,) in conn.execute("SELECT recipients FROM message_meta"):
        for bracketed, bare in _RECIPIENT_ADDR.findall(recipients or ""):
            counts[(bracketed or bare).lower()] += 1
    return set(counts)


def suggestions(conn: sqlite3.Connection) -> list[dict]:
    per_sender: dict[str, SenderStats] = {}
    for r in conn.execute("SELECT sender_address, sender_name, subject, date_utc, bulk FROM message_meta "
                          "WHERE sender_address != '' ORDER BY date_utc DESC"):
        stats = per_sender.get(r["sender_address"])
        if stats is None:
            stats = per_sender[r["sender_address"]] = SenderStats(r["sender_address"], r["sender_name"] or "",
                                                                 last_date=r["date_utc"] or "")
        stats.messages += 1
        stats.bulk += r["bulk"] or 0
        if len(stats.subjects) < 3 and r["subject"] and r["subject"] not in stats.subjects:
            stats.subjects.append(r["subject"])

    written_to = _recipient_addresses(conn)
    # Senders who also receive mail are people the user corresponds with (including the user).
    candidates: dict[str, tuple[SenderStats, list[str]]] = {}
    for s in per_sender.values():
        # Low-volume addresses still count toward a company-wide domain rule; the minimum is
        # applied to each suggestion below.
        if s.address in written_to:
            continue
        domain = s.address.rpartition("@")[2]
        reasons = []
        if registrable_domain(domain) in SOCIAL_DOMAINS:
            reasons.append("social network")
        if s.bulk * 2 >= s.messages:
            reasons.append("bulk mail")
        if _AUTOMATED_LOCAL.search(s.address.partition("@")[0]):
            reasons.append("automated address")
        if reasons:
            reasons.append("never written to")
            candidates[s.address] = (s, reasons)

    # Group a company's addresses into one domain rule, unless the domain is a mailbox provider or
    # someone on it is a correspondent.
    by_domain: dict[str, list[str]] = defaultdict(list)
    for address in candidates:
        by_domain[registrable_domain(address.rpartition("@")[2])].append(address)
    correspondents_domains = {registrable_domain(a.rpartition("@")[2]) for a in written_to if "@" in a}

    results = []
    for domain, addresses in by_domain.items():
        stats = [candidates[a][0] for a in addresses]
        group = (len(addresses) >= 2 and domain not in FREEMAIL_DOMAINS and domain not in correspondents_domains
                 and sum(s.messages for s in stats) >= MIN_MESSAGES)
        if group:
            reasons = sorted({reason for a in addresses for reason in candidates[a][1]},
                             key=["social network", "bulk mail", "automated address", "never written to"].index)
            results.append({
                "pattern": domain, "kind": "domain", "messages": sum(s.messages for s in stats),
                "lastDate": max(s.last_date for s in stats), "reasons": reasons,
                "name": next((s.name for s in stats if s.name), ""),
                "addresses": sorted(addresses, key=lambda a: -candidates[a][0].messages),
                "subjects": [subj for s in sorted(stats, key=lambda s: -s.messages) for subj in s.subjects][:3],
            })
        else:
            for address in addresses:
                s, reasons = candidates[address]
                if s.messages < MIN_MESSAGES:
                    continue
                results.append({"pattern": address, "kind": "address", "messages": s.messages,
                                "lastDate": s.last_date, "reasons": reasons, "name": s.name,
                                "addresses": [address], "subjects": s.subjects})
    results.sort(key=lambda r: -r["messages"])
    return results[:MAX_SUGGESTIONS]


def count_matching(conn: sqlite3.Connection, rule: Rule) -> tuple[int, str | None]:
    """How many already-extracted messages a rule matches, and the most recent date."""
    if rule.kind == "address":
        row = conn.execute("SELECT COUNT(*), MAX(date_utc) FROM message_meta WHERE sender_address = ?",
                           (rule.pattern,)).fetchone()
    else:
        row = conn.execute("SELECT COUNT(*), MAX(date_utc) FROM message_meta WHERE sender_address LIKE ? "
                           "OR sender_address LIKE ?", (f"%@{rule.pattern}", f"%.{rule.pattern}")).fetchone()
    return row[0], row[1]
