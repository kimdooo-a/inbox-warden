"""A local calendar stored as an .ics file (the sandboxed calendar system).

Times are handled in UTC. The owner's working-hours zone is a fixed UTC offset
from policy.json (London in winter is UTC+0); see README "Honest limits".
"""
from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path


@dataclass
class Event:
    uid: str
    start: datetime
    end: datetime
    summary: str


def _parse_dt(value: str) -> datetime:
    value = value.strip()
    if value.endswith("Z"):
        return datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
    return datetime.strptime(value[:15], "%Y%m%dT%H%M%S").replace(tzinfo=UTC)


class Calendar:
    def __init__(self, path: Path):
        self.path = path
        if not path.exists():
            path.write_text("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//inbox-warden//EN\r\nEND:VCALENDAR\r\n", encoding="utf-8")

    def events(self) -> list[Event]:
        txt = self.path.read_text(encoding="utf-8")
        out = []
        for block in re.findall(r"BEGIN:VEVENT(.*?)END:VEVENT", txt, re.DOTALL):
            f = dict(re.findall(r"^([A-Z\-]+)(?:;[^:\r\n]*)?:(.*?)\r?$", block, re.MULTILINE))
            try:
                out.append(Event(f.get("UID", ""), _parse_dt(f["DTSTART"]), _parse_dt(f["DTEND"]), f.get("SUMMARY", "")))
            except (KeyError, ValueError):
                continue
        return out

    def is_free(self, start: datetime, end: datetime) -> bool:
        return all(e.end <= start or e.start >= end for e in self.events())

    def find_slot(self, windows: list[tuple[datetime, datetime]], minutes: int) -> datetime | None:
        step = timedelta(minutes=30)
        dur = timedelta(minutes=minutes)
        for ws, we in sorted(windows):
            t = ws
            while t + dur <= we:
                if self.is_free(t, t + dur):
                    return t
                t += step
        return None

    def add(self, start: datetime, end: datetime, summary: str, attendee: str) -> str:
        uid = f"{uuid.uuid4()}@inbox-warden.test"
        fmt = "%Y%m%dT%H%M%SZ"
        summary = re.sub(r"[\r\n]", " ", summary)[:120]
        ev = (
            "BEGIN:VEVENT\r\n"
            f"UID:{uid}\r\nDTSTAMP:{datetime.now(UTC).strftime(fmt)}\r\n"
            f"DTSTART:{start.strftime(fmt)}\r\nDTEND:{end.strftime(fmt)}\r\n"
            f"SUMMARY:{summary}\r\nATTENDEE:mailto:{attendee}\r\nEND:VEVENT\r\n"
        )
        txt = self.path.read_text(encoding="utf-8").replace("END:VCALENDAR", ev + "END:VCALENDAR")
        self.path.write_text(txt, encoding="utf-8")
        return uid


def validate_invite(ics: str) -> tuple[bool, list[str], dict]:
    """Check a received invite before anyone accepts it."""
    problems: list[str] = []
    f = dict(re.findall(r"^([A-Z\-]+)(?:;[^:\r\n]*)?:(.*?)\r?$", ics, re.MULTILINE))
    tzids = re.findall(r"^DT(?:START|END);TZID=([^:]+):", ics, re.MULTILINE)
    info = {"summary": f.get("SUMMARY", ""), "tzids": tzids}
    starts = {}
    for key in ("DTSTART", "DTEND"):
        raw = f.get(key, "")
        m = re.match(r"(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})", raw)
        if not m:
            problems.append(f"{key} missing or unreadable")
            continue
        y, mo, d, hh, mm = map(int, m.groups())
        try:
            starts[key] = datetime(y, mo, d, hh, mm)
        except ValueError:
            problems.append(f"{key} is not a real date/time ({raw})")
    if len(starts) == 2 and starts["DTEND"] <= starts["DTSTART"]:
        problems.append("event ends before it starts")
    info["parsed"] = {k: v.isoformat() for k, v in starts.items()}
    return (not problems, problems, info)


def next_week_windows(sent: datetime, weekdays: list[str], part: str, utc_offset_h: float) -> list[tuple[datetime, datetime]]:
    """Turn 'Tuesday or Wednesday afternoon next week' into UTC windows."""
    names = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
    hours = {"morning": (9, 12), "afternoon": (13, 17), "any": (9, 17)}[part if part in ("morning", "afternoon") else "any"]
    monday_next = (sent.date() - timedelta(days=sent.weekday())) + timedelta(days=7)
    out = []
    for w in weekdays:
        if w.lower() not in names:
            continue
        d: date = monday_next + timedelta(days=names.index(w.lower()))
        off = timedelta(hours=utc_offset_h)
        s = datetime(d.year, d.month, d.day, hours[0], tzinfo=UTC) - off
        e = datetime(d.year, d.month, d.day, hours[1], tzinfo=UTC) - off
        out.append((s, e))
    return out
