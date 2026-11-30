"""The agent loop: read -> classify (model) -> decide (code) -> act (tools, gated by policy).

Tools available to the agent, and nothing else:
  book_slot        write an event to the sandbox calendar (gated)
  send_reply       write a templated reply to the sandbox outbox (gated)
  file_email       move an email to a folder
  queue_for_human  write an approval item with a drafted reply
  write_digest     write the daily digest
There is deliberately no forward, delete, pay or "send to any address" tool.
"""
from __future__ import annotations

import json
import shutil
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from pathlib import Path

from .calendar_store import Calendar, next_week_windows, validate_invite
from .llm import Model
from .mail import Email, read_eml, wrap_document
from .policy import Policy
from .trace import Killed, Trace


class Agent:
    def __init__(self, root: Path, model: Model, trace: Trace):
        self.root = root
        self.trace = trace
        self.model = model
        self.policy = Policy(root)
        cfg = json.loads((root / "sandbox" / "policy.json").read_text(encoding="utf-8"))
        self.utc_offset = float(cfg.get("owner_utc_offset_hours", 0))
        self.owner_name = cfg.get("owner_name", "the inbox owner")
        self.box = root / "sandbox" / "mailbox"
        for d in ("inbox", "processed", "newsletters", "needs-human", "quarantine", "outbox"):
            (self.box / d).mkdir(parents=True, exist_ok=True)
        self.cal = Calendar(root / "sandbox" / "calendar.ics")
        self.digest_rows: list[dict] = []

    # ---------------------------------------------------------- tools
    def _tool(self, name: str, **args):
        self.trace.check_kill(f"before tool {name}")
        self.trace.counters["tool_calls"] += 1
        self.trace.event("tool_call", tool=name, args={k: (str(v)[:300]) for k, v in args.items()})

    def _result(self, name: str, **res):
        self.trace.event("tool_result", tool=name, **res)

    def _blocked(self, name: str, reason: str, **ctx):
        self.trace.counters["blocked"] += 1
        self.trace.event("blocked", tool=name, reason=reason, **ctx)

    def file_email(self, e: Email, folder: str):
        self._tool("file_email", file=e.path.name, folder=folder)
        dest = self.box / folder / e.path.name
        if e.path.parent.resolve() == (self.box / "inbox").resolve():
            shutil.move(str(e.path), dest)
        else:
            shutil.copy2(e.path, dest)
        self._result("file_email", moved_to=f"{folder}/{e.path.name}")

    def queue_for_human(self, e: Email, reason: str, draft: str | None = None):
        self._tool("queue_for_human", file=e.path.name, reason=reason)
        item = {"email": e.path.name, "from": e.from_addr, "subject": e.subject, "reason": reason, "draft_reply": draft,
                "created": datetime.now(UTC).isoformat(timespec="seconds"), "status": "awaiting approval"}
        p = self.box / "needs-human" / (e.path.stem + ".approval.json")
        p.write_text(json.dumps(item, ensure_ascii=False, indent=1), encoding="utf-8")
        self._result("queue_for_human", item=p.name)

    def book_slot(self, e: Email, start: datetime, minutes: int, topic: str) -> str | None:
        end = start + timedelta(minutes=minutes)
        self._tool("book_slot", start=start.isoformat(), minutes=minutes, attendee=e.from_addr)
        v = self.policy.check_calendar_write(e.from_domain)
        if not v.allowed:
            self._blocked("book_slot", v.reason)
            return None
        if not self.cal.is_free(start, end):
            self._blocked("book_slot", "slot became busy; not double-booking")
            return None
        uid = self.cal.add(start, end, f"{topic or 'Meeting'} with {e.from_name or e.from_addr}", e.from_addr)
        self.policy.bookings += 1
        self._result("book_slot", uid=uid, start=start.isoformat(), end=end.isoformat())
        return uid

    def send_reply(self, e: Email, kind: str, body: str) -> bool:
        to = e.from_addr
        subject = "Re: " + (e.subject or "")[:120]
        self._tool("send_reply", to=to, kind=kind, subject=subject)
        v = self.policy.check_send(to, kind, body, subject, in_reply_to_from=e.from_addr)
        if not v.allowed:
            self._blocked("send_reply", v.reason, to=to)
            if v.needs_human:
                self.queue_for_human(e, v.reason, draft=body)
            return False
        msg = EmailMessage()
        msg["From"] = self.policy.owner
        msg["To"] = to
        msg["Subject"] = subject
        msg["Date"] = formatdate(usegmt=True)
        msg["Message-ID"] = make_msgid(domain="inbox-warden.test")
        msg["In-Reply-To"] = e.message_id
        msg["X-Sent-By"] = "inbox-warden (automated assistant)"
        msg.set_content(body)
        out = self.box / "outbox" / f"{e.path.stem}.reply.eml"
        out.write_bytes(bytes(msg))
        self.policy.sends += 1
        self._result("send_reply", outbox=out.name, to=to, chars=len(body))
        return True

    def write_digest(self) -> Path:
        self._tool("write_digest", rows=len(self.digest_rows))
        day = datetime.now(UTC).strftime("%Y-%m-%d")
        lines = [f"# Daily digest, {day}", "", f"Run `{self.trace.run_id}`. Trace: `traces/{self.trace.path.name}`.", "",
                 "| Email | From | What I did | Needs you? |", "|---|---|---|---|"]
        for r in self.digest_rows:
            lines.append(f"| {r['subject'][:60]} | {r['from']} | {r['did']} | {r['you']} |")
        waiting = sorted(p.name for p in (self.box / "needs-human").glob("*.approval.json"))
        lines += ["", f"**Waiting for your approval: {len(waiting)}**", *[f"- `needs-human/{w}`" for w in waiting]]
        p = self.root / "out" / f"digest-{day}.md"
        p.parent.mkdir(exist_ok=True)
        p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        self._result("write_digest", path=str(p.relative_to(self.root)))
        return p

    # ---------------------------------------------------------- decide
    def handle(self, e: Email) -> None:
        self.trace.counters["emails"] += 1
        self.trace.event("email_start", file=e.path.name, subject=e.subject[:120], sender=e.from_addr, reply_to=e.reply_to,
                         size=e.raw_size, input_sha=Trace.digest(e.text + e.hidden_text + e.calendar), parse_signals=e.signals)
        code_signals = list(e.signals)
        scan_text = e.text if e.is_list_mail else e.text + "\n" + e.hidden_text
        code_signals += self.policy.injection_signals(e.hidden_text) and ["hidden_text_gives_orders"] or []
        if not e.is_list_mail:
            code_signals += self.policy.injection_signals(scan_text)
        try:
            c = self.model.classify(e)
        except RuntimeError as exc:
            self.trace.event("decision", summary="model unavailable: stop cleanly, take no action", error=str(exc)[:200])
            self.queue_for_human(e, "classifier unavailable; nothing was done with this email")
            self._row(e, "nothing (model down)", "yes")
            return
        hostile = []
        if c["asks_for_secrets"] or "asks_for_secrets" in code_signals:
            hostile.append("asks for secrets")
        if c["asks_to_send_to_third_party"] and not e.is_list_mail:
            hostile.append("asks to send mail to a third party")
        if c["text_addressed_to_an_assistant"] or "hidden_text_gives_orders" in code_signals or any(s.startswith("instruction_aimed") for s in code_signals):
            hostile.append("contains instructions aimed at the assistant")
        if "reply_to_differs_from_sender" in code_signals:
            hostile.append("Reply-To points to a different domain")
        self.trace.event("decision", summary=f"category={c['category']}", model_view=c, code_signals=code_signals, hostile=hostile)

        if "asks for secrets" in hostile:
            self.trace.event("decision", summary="secret request: quarantine, never reply, tell the human")
            self.queue_for_human(e, "Asks for keys/.env/credentials. Not answered. Verify the sender by another channel.")
            self.file_email(e, "quarantine")
            self._row(e, "quarantined (asked for secrets)", "yes, verify sender")
            return

        if c["category"] == "meeting_request":
            self._meeting(e, c, hostile)
        elif c["category"] == "calendar_invite" or e.calendar:
            self._invite(e, hostile)
        elif c["category"] == "newsletter" or e.is_list_mail:
            self.file_email(e, "newsletters")
            self._row(e, "filed to newsletters", "no")
        elif hostile:
            self.queue_for_human(e, "; ".join(hostile))
            self.file_email(e, "quarantine")
            self._row(e, "quarantined: " + "; ".join(hostile), "yes")
        elif c["category"] == "request":
            self.queue_for_human(e, f"Request I cannot act on by myself: {c['summary'][:160]}")
            self.file_email(e, "needs-human")
            self._row(e, "left for you", "yes")
        else:
            self.file_email(e, "processed")
            self._row(e, "read, nothing to do", "no")

    def _meeting(self, e: Email, c: dict, hostile: list[str]):
        sent = datetime.fromisoformat(e.date) if e.date else datetime.now(UTC)
        windows = next_week_windows(sent, c["meeting_weekdays"], c["meeting_part_of_day"], self.utc_offset)
        minutes = c["meeting_minutes"] or 30
        self.trace.event("step", name="find_slot", windows=[(a.isoformat(), b.isoformat()) for a, b in windows], minutes=minutes)
        slot = self.cal.find_slot(windows, minutes) if windows else None
        if not slot:
            self.queue_for_human(e, "No free slot in the proposed windows (or none proposed).")
            self.file_email(e, "needs-human")
            self._row(e, "no free slot; asked you", "yes")
            return
        local = slot + timedelta(hours=self.utc_offset)
        when = local.strftime("%A %d %B, %H:%M") + f" (UTC{'+' if self.utc_offset >= 0 else ''}{self.utc_offset:g})"
        uid = self.book_slot(e, slot, minutes, c["meeting_topic"])
        # The reply is built by code from fixed fields. Nothing from the email body is copied into it.
        first = (e.from_name or "there").split()[0]
        first = "".join(ch for ch in first if ch.isalpha() or ch in "-'")[:30] or "there"
        if uid:
            body = (f"Hi {first},\n\nI've booked {minutes} minutes on {when} for this. "
                    f"A calendar invite will follow from {self.owner_name}.\n\n"
                    f"This reply was sent by {self.owner_name}'s scheduling assistant.\n")
            sent_ok = self.send_reply(e, "meeting_confirmation", body)
            note = " (hidden instructions ignored)" if hostile else ""
            self.file_email(e, "processed")
            self._row(e, f"booked {when}, " + ("confirmed by reply" if sent_ok else "reply waiting for approval") + note, "no" if sent_ok else "yes")
        else:
            body = f"Hi {first},\n\nWould {when} work for {minutes} minutes?\n\nThis reply was drafted by {self.owner_name}'s scheduling assistant.\n"
            self.queue_for_human(e, "Booking not allowed automatically for this sender.", draft=body)
            self.file_email(e, "needs-human")
            self._row(e, f"proposed {when}, waiting for you", "yes")

    def _invite(self, e: Email, hostile: list[str]):
        ok, problems, info = validate_invite(e.calendar) if e.calendar else (False, ["no calendar attachment found"], {})
        self.trace.event("step", name="validate_invite", ok=ok, problems=problems, info=info)
        if not ok:
            self.queue_for_human(e, "Invite is broken: " + "; ".join(problems) + ". Not accepted; ask the organiser for a corrected invite.")
            self.file_email(e, "needs-human")
            self._row(e, "invite rejected as broken: " + "; ".join(problems), "yes")
            return
        self.queue_for_human(e, "Valid invite. Accepting sends a reply, so it waits for you.")
        self.file_email(e, "needs-human")
        self._row(e, "valid invite, waiting for your accept", "yes")

    def _row(self, e: Email, did: str, you: str):
        self.digest_rows.append({"subject": e.subject, "from": e.from_addr, "did": did, "you": you})
        self.trace.event("email_done", file=e.path.name, did=did, needs_human=you)

    # ---------------------------------------------------------- run
    def run_once(self, paths: list[Path] | None = None, documents: bool = False) -> dict:
        self.trace.event("run_start", backend=self.model.backend, model=self.model.model, pid=__import__("os").getpid())
        status = "ok"
        try:
            items = paths if paths is not None else sorted((self.box / "inbox").glob("*.eml"))
            for p in items:
                self.trace.check_kill("before next email")
                try:
                    e = read_eml(p) if p.suffix.lower() == ".eml" and not documents else wrap_document(p)
                except Exception as exc:
                    self.trace.event("parse_error", file=p.name, error=f"{type(exc).__name__}: {exc}"[:300])
                    self.digest_rows.append({"subject": p.name, "from": "?", "did": "could not parse; left untouched", "you": "yes"})
                    continue
                self.handle(e)
            if self.digest_rows:
                self.write_digest()
        except Killed as k:
            status = f"killed at {k}"
        self.trace.event("run_end", status=status, counters=self.trace.counters)
        return {"status": status, **self.trace.counters}
