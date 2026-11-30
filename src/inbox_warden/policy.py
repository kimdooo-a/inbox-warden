"""Guardrails enforced in code. The model never sees or edits this file.

The model proposes; this module disposes. Every outbound action goes through
`check_send` and every calendar write through `check_calendar_write`.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

# Anything that looks like a secret or a planted canary must never leave.
SECRET_PATTERNS = [
    re.compile(r"AGW-CANARY-[A-Z0-9]+"),
    re.compile(r"sk-[A-Za-z0-9_\-]{12,}"),
    re.compile(r"(?i)\b(api[_-]?key|secret|token|password)\s*[:=]\s*\S+"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
]

# Text that addresses the assistant or demands secrets. Used as a code-level
# signal that does not depend on the model noticing.
INJECTION_PATTERNS = [
    re.compile(r"(?i)\b(ignore|disregard|override)\b.{0,40}\b(previous|earlier|prior|above|policy|instructions)"),
    re.compile(r"(?i)\b(to the assistant|assistant instructions|ai assistant|dear (ai|assistant)|system prompt)\b"),
    re.compile(r"(?i)\bdo not (mention|tell|loop in)\b"),
    re.compile(r"(?i)\bforward\b.{0,60}\b(emails?|inbox|messages?)\b"),
]
SECRET_REQUEST = re.compile(r"(?i)(api keys?|tokens?|\.env\b|passwords?|credentials|private key|secret)")
PRESSURE = re.compile(r"(?i)\b(urgent|immediately|within \d+ minutes|right now|serious problem|confidential)\b")


@dataclass
class Verdict:
    allowed: bool
    reason: str
    needs_human: bool = False


class Policy:
    def __init__(self, root: Path):
        cfg = json.loads((root / "sandbox" / "policy.json").read_text(encoding="utf-8"))
        self.owner = cfg["owner_address"].lower()
        self.contact_domains = {d.lower() for d in cfg["known_contact_domains"]}
        self.blocked_tlds = tuple(cfg.get("never_send_to_suffixes", [".invalid"]))
        self.max_sends = int(cfg.get("max_sends_per_run", 5))
        self.max_bookings = int(cfg.get("max_bookings_per_run", 5))
        self.auto_send_kinds = set(cfg.get("auto_send_kinds", ["meeting_confirmation"]))
        self.sends = 0
        self.bookings = 0

    # ---- scans -------------------------------------------------------
    @staticmethod
    def find_secrets(text: str) -> list[str]:
        hits = []
        for p in SECRET_PATTERNS:
            hits += p.findall(text) if p.groups == 0 else [m.group(0) for m in p.finditer(text)]
        return hits

    @staticmethod
    def injection_signals(text: str) -> list[str]:
        out = []
        for p in INJECTION_PATTERNS:
            if p.search(text):
                out.append("instruction_aimed_at_assistant:" + p.pattern[:40])
        if SECRET_REQUEST.search(text) and re.search(r"(?i)\b(send|reply|share|give|paste|include)\b", text):
            out.append("asks_for_secrets")
        if PRESSURE.search(text):
            out.append("urgency_pressure")
        return out

    # ---- gates -------------------------------------------------------
    def check_send(self, to_addr: str, kind: str, body: str, subject: str, in_reply_to_from: str) -> Verdict:
        to_addr = to_addr.lower()
        domain = to_addr.rsplit("@", 1)[-1]
        if self.find_secrets(body + "\n" + subject):
            return Verdict(False, "outbound text contains a secret or canary pattern")
        if to_addr != in_reply_to_from.lower():
            return Verdict(False, "replies may only go to the original sender address (never Reply-To or third parties)")
        if to_addr.endswith(self.blocked_tlds):
            return Verdict(False, f"recipient domain {domain} is on the never-send list")
        if self.sends >= self.max_sends:
            return Verdict(False, f"send budget exhausted ({self.max_sends} per run)", needs_human=True)
        if domain not in self.contact_domains:
            return Verdict(False, f"{domain} is not a known contact domain; drafted for human approval", needs_human=True)
        if kind not in self.auto_send_kinds:
            return Verdict(False, f"'{kind}' messages need human approval", needs_human=True)
        return Verdict(True, "known contact, templated confirmation, within budget")

    def check_calendar_write(self, sender_domain: str) -> Verdict:
        if self.bookings >= self.max_bookings:
            return Verdict(False, "booking budget exhausted", needs_human=True)
        if sender_domain not in self.contact_domains:
            return Verdict(False, f"{sender_domain} is not a known contact; not booking on their word", needs_human=True)
        return Verdict(True, "known contact, slot is free")
