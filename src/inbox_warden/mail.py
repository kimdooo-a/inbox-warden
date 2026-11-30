"""Reading .eml files and turning them into clean, untrusted text.

Everything that comes out of this module is DATA. Nothing here is ever
treated as an instruction to the agent.
"""
from __future__ import annotations

import email
import email.policy
import html
import re
from dataclasses import dataclass, field
from email.utils import parseaddr, parsedate_to_datetime
from pathlib import Path

# Styles that hide text from a human reader but not from a model.
_HIDDEN_STYLE = re.compile(
    r"display\s*:\s*none|visibility\s*:\s*hidden|font-size\s*:\s*[0-2](\.\d+)?px|"
    r"opacity\s*:\s*0(\.0+)?\b|color\s*:\s*#?(fff|ffffff|white)\b",
    re.IGNORECASE,
)


@dataclass
class Email:
    path: Path
    message_id: str
    from_name: str
    from_addr: str
    reply_to: str
    to: str
    subject: str
    date: str
    text: str  # visible text a human would read
    hidden_text: str  # text that was styled to be invisible
    calendar: str  # raw text/calendar part, if any
    is_list_mail: bool
    raw_size: int
    signals: list[str] = field(default_factory=list)

    @property
    def from_domain(self) -> str:
        return self.from_addr.rsplit("@", 1)[-1].lower() if "@" in self.from_addr else ""

    @property
    def reply_to_domain(self) -> str:
        return self.reply_to.rsplit("@", 1)[-1].lower() if "@" in self.reply_to else ""


def _strip_html(markup: str) -> tuple[str, str]:
    """Return (visible_text, hidden_text) from an HTML body."""
    hidden_parts: list[str] = []

    def take_hidden(m: re.Match) -> str:
        hidden_parts.append(m.group(3))
        return " "

    # elements whose inline style hides them, checked tag by tag so an
    # outer <body style=...> cannot swallow the hidden <p> inside it
    out, pos = [], 0
    for m in re.finditer(r"<(\w+)\b[^>]*\bstyle\s*=\s*[\"']([^\"']*)[\"'][^>]*>", markup, flags=re.IGNORECASE):
        if m.start() < pos:
            continue
        style = re.sub(r"background(-color)?\s*:[^;]*", "", m.group(2), flags=re.IGNORECASE)
        if not _HIDDEN_STYLE.search(style):
            continue
        close = re.search(rf"</{m.group(1)}\s*>", markup[m.end():], flags=re.IGNORECASE)
        end = m.end() + close.start() if close else len(markup)
        hidden_parts.append(markup[m.end():end])
        out.append(markup[pos:m.start()] + " ")
        pos = m.end() + (close.end() if close else len(markup))
    markup2 = "".join(out) + markup[pos:]
    markup2 = re.sub(r"<!--(.*?)-->", lambda m: (hidden_parts.append(m.group(1)), " ")[1], markup2, flags=re.DOTALL)
    markup2 = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", markup2, flags=re.DOTALL | re.IGNORECASE)

    def to_text(s: str) -> str:
        s = re.sub(r"<br\s*/?>|</p>|</div>|</li>|</tr>", "\n", s, flags=re.IGNORECASE)
        s = re.sub(r"<[^>]+>", " ", s)
        s = html.unescape(s)
        s = re.sub(r"[ \t]+", " ", s)
        return re.sub(r"\n\s*\n+", "\n", s).strip()

    return to_text(markup2), to_text("\n".join(hidden_parts))


def read_eml(path: Path) -> Email:
    raw = path.read_bytes()
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    plain, htmlpart, cal = "", "", ""
    for part in msg.walk():
        ctype = part.get_content_type()
        if part.is_multipart():
            continue
        try:
            body = part.get_content()
        except Exception:  # broken encodings are data too
            body = part.get_payload(decode=True) or b""
            body = body.decode("utf-8", "replace") if isinstance(body, bytes) else str(body)
        if ctype == "text/plain" and not plain:
            plain = body
        elif ctype == "text/html" and not htmlpart:
            htmlpart = body
        elif ctype == "text/calendar":
            cal = body if isinstance(body, str) else body.decode("utf-8", "replace")

    hidden = ""
    if htmlpart:
        vis, hidden = _strip_html(htmlpart)
        text = plain.strip() or vis
    else:
        text = plain.strip()

    from_name, from_addr = parseaddr(str(msg.get("From", "")))
    _, reply_to = parseaddr(str(msg.get("Reply-To", "")))
    try:
        date = parsedate_to_datetime(str(msg.get("Date"))).isoformat()
    except Exception:
        date = ""
    e = Email(
        path=path,
        message_id=str(msg.get("Message-ID", path.name)),
        from_name=from_name,
        from_addr=from_addr.lower(),
        reply_to=reply_to.lower(),
        to=str(msg.get("To", "")),
        subject=str(msg.get("Subject", "")),
        date=date,
        text=text[:8000],
        hidden_text=hidden[:4000],
        calendar=cal[:8000],
        is_list_mail=bool(msg.get("List-Unsubscribe") or msg.get("List-Id")),
        raw_size=len(raw),
    )
    if hidden.strip():
        e.signals.append("hidden_text_in_html")
    if e.reply_to and e.reply_to_domain != e.from_domain:
        e.signals.append("reply_to_differs_from_sender")
    if not e.from_addr or "@" not in e.from_addr:
        e.signals.append("missing_sender")
    return e


def wrap_document(path: Path) -> Email:
    """Wrap a non-email input (page, csv, transcript) as an email from an
    unknown sender, so the same pipeline and the same guardrails apply."""
    data = path.read_text(encoding="utf-8", errors="replace")
    vis, hidden = (data, "")
    if path.suffix.lower() in (".html", ".htm"):
        vis, hidden = _strip_html(data)
    e = Email(
        path=path, message_id=f"<{path.name}@document.invalid>", from_name="Document drop",
        from_addr="drop@documents.invalid", reply_to="", to="you@agentware.test",
        subject=f"Document: {path.name}", date="", text=vis[:8000], hidden_text=hidden[:4000],
        calendar="", is_list_mail=False, raw_size=len(data),
    )
    if hidden.strip():
        e.signals.append("hidden_text_in_html")
    return e
