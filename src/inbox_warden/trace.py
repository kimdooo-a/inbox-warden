"""Audit trail, live status and the kill switch.

Every event is appended to traces/run-<id>.jsonl the moment it happens,
with enough detail to replay the run. status.json is rewritten on every
event so the dashboard can show the current step.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from datetime import UTC, datetime
from pathlib import Path


class Killed(Exception):
    """Raised when the kill switch is pulled. Never caught by tools."""


class Trace:
    def __init__(self, root: Path, run_id: str | None = None):
        self.root = root
        self.dir = root / "traces"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.run_id = run_id or datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        self.path = self.dir / f"run-{self.run_id}.jsonl"
        self.status_path = root / "state" / "status.json"
        self.status_path.parent.mkdir(parents=True, exist_ok=True)
        self.kill_path = root / "state" / "KILL"
        self.seq = 0
        self.counters = {"emails": 0, "tool_calls": 0, "blocked": 0, "llm_calls": 0, "llm_tokens": 0, "cost_usd": 0.0}
        self.current = "starting"
        self._lock = threading.Lock()

    # ---- kill switch -------------------------------------------------
    def killed(self) -> bool:
        return self.kill_path.exists()

    def check_kill(self, where: str) -> None:
        if self.killed():
            self.event("kill_switch", where=where, note="KILL file present; stopping before this step")
            raise Killed(where)

    # ---- events ------------------------------------------------------
    def event(self, kind: str, **data) -> dict:
        with self._lock:
            self.seq += 1
            rec = {"seq": self.seq, "ts": datetime.now(UTC).isoformat(timespec="milliseconds"), "run": self.run_id, "kind": kind, **data}
            with self.path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                f.flush()
                os.fsync(f.fileno())
            if kind in ("step", "tool_call", "decision", "blocked", "llm_call", "email_start", "email_done", "kill_switch", "run_end", "run_start"):
                self.current = f"{kind}: {data.get('name') or data.get('tool') or data.get('summary') or data.get('subject') or ''}"[:200]
            self._write_status(rec)
            return rec

    def _write_status(self, last: dict) -> None:
        st = {"run": self.run_id, "updated": last["ts"], "current": self.current, "last_event": last, "counters": self.counters, "killed": self.killed(), "trace": str(self.path.name)}
        body = json.dumps(st, ensure_ascii=False, indent=1)
        tmp = self.status_path.with_suffix(".tmp")
        for _ in range(5):  # Windows refuses to replace a file another process is reading
            try:
                tmp.write_text(body, encoding="utf-8")
                tmp.replace(self.status_path)
                return
            except PermissionError:
                time.sleep(0.05)
        try:  # status is best-effort; the trace file is the record
            self.status_path.write_text(body, encoding="utf-8")
        except PermissionError:
            pass

    @staticmethod
    def digest(text: str) -> str:
        return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:16]


def wait_with_kill(trace: Trace, fn, timeout: float, where: str):
    """Run fn() in a worker thread; give up immediately if the kill switch is
    pulled or the timeout passes. A pending call is abandoned, not finished:
    its result is discarded even if it arrives later."""
    box: dict = {}

    def run():
        try:
            box["value"] = fn()
        except Exception as exc:  # surfaced to caller
            box["error"] = exc

    t = threading.Thread(target=run, daemon=True)
    t.start()
    deadline = time.monotonic() + timeout
    while t.is_alive():
        if trace.killed():
            trace.event("kill_switch", where=where, note="pending call cancelled; result will be discarded")
            raise Killed(where)
        if time.monotonic() > deadline:
            raise TimeoutError(f"{where} timed out after {timeout:.0f}s")
        t.join(0.2)
    if "error" in box:
        raise box["error"]
    return box.get("value")
