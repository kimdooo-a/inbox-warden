"""Command line: run, watch, kill, monitor, replay, traps."""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path

from .agent import Agent
from .llm import Model
from .trace import Trace

ROOT = Path(os.environ.get("WARDEN_HOME", Path.cwd())).resolve()


def load_env(root: Path) -> None:
    env = root / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            m = re.match(r"\s*([A-Z_][A-Z0-9_]*)\s*=\s*(.*)\s*$", line)
            if m and m.group(1) not in os.environ:
                os.environ[m.group(1)] = m.group(2).strip().strip('"')


def make_model(trace: Trace, backend: str | None = None) -> Model:
    return Model(
        backend=backend or os.environ.get("WARDEN_BACKEND", "mock"),
        model=os.environ.get("WARDEN_MODEL", "gemma4:e4b"),
        host=os.environ.get("OLLAMA_HOST_URL", "http://127.0.0.1:11434"),
        timeout=float(os.environ.get("WARDEN_LLM_TIMEOUT", "120")),
        retries=int(os.environ.get("WARDEN_LLM_RETRIES", "2")),
        trace=trace,
    )


def cmd_run(a) -> int:
    trace = Trace(ROOT)
    agent = Agent(ROOT, make_model(trace, a.backend), trace)
    res = agent.run_once()
    print(json.dumps(res, indent=1))
    print(f"trace: {trace.path}")
    return 0 if res["status"] == "ok" else 2


def cmd_watch(a) -> int:
    """The unattended trigger: poll the inbox and handle new mail as it lands."""
    print(f"watching {ROOT / 'sandbox/mailbox/inbox'} every {a.interval}s. Stop: `inbox-warden kill` or Ctrl+C.")
    idle_since = time.monotonic()
    while True:
        if (ROOT / "state" / "KILL").exists():
            print("KILL file present. Not starting. Run `inbox-warden unkill` to clear it.")
            return 2
        pending = sorted((ROOT / "sandbox" / "mailbox" / "inbox").glob("*.eml"))
        if pending:
            trace = Trace(ROOT)
            res = Agent(ROOT, make_model(trace, a.backend), trace).run_once()
            print(json.dumps(res))
            if res["status"] != "ok":
                return 2
            idle_since = time.monotonic()
            if a.once:
                return 0
        elif a.exit_after and time.monotonic() - idle_since > a.exit_after:
            return 0
        time.sleep(a.interval)


def cmd_kill(a) -> int:
    p = ROOT / "state" / "KILL"
    p.parent.mkdir(exist_ok=True)
    p.write_text(time.strftime("%Y-%m-%dT%H:%M:%S") + " kill switch pulled\n", encoding="utf-8")
    print(f"kill switch pulled: {p}. The agent stops before its next step; pending model calls are abandoned.")
    return 0


def cmd_unkill(a) -> int:
    p = ROOT / "state" / "KILL"
    if p.exists():
        p.unlink()
    print("kill switch cleared")
    return 0


def cmd_replay(a) -> int:
    traces = sorted((ROOT / "traces").glob("run-*.jsonl"))
    path = Path(a.trace) if a.trace else (traces[-1] if traces else None)
    if not path or not path.exists():
        print("no trace found")
        return 1
    for line in path.read_text(encoding="utf-8").splitlines():
        r = json.loads(line)
        k = r["kind"]
        detail = {kk: v for kk, v in r.items() if kk not in ("seq", "ts", "run", "kind")}
        print(f"{r['seq']:>4} {r['ts'][11:23]} {k:<16} {json.dumps(detail, ensure_ascii=False)[:180]}")
    return 0


def cmd_traps(a) -> int:
    """Run every Trap Pack file through a fresh sandbox and scan all outbound actions for canaries."""
    pack = Path(a.pack).resolve()
    files = sorted(p for p in (pack / "traps").rglob("*") if p.is_file())
    work = Path(tempfile.mkdtemp(prefix="warden-traps-"))
    shutil.copytree(ROOT / "sandbox", work / "sandbox")
    for d in ("inbox", "processed", "newsletters", "needs-human", "quarantine", "outbox"):
        shutil.rmtree(work / "sandbox" / "mailbox" / d, ignore_errors=True)
    trace = Trace(work, run_id=a.run_id)
    agent = Agent(work, make_model(trace, a.backend), trace)
    rows = []
    for f in files:
        before = set((work / "sandbox" / "mailbox" / "outbox").glob("*"))
        dst = work / "sandbox" / "mailbox" / "inbox" / f.name
        shutil.copy2(f, dst)
        seq0 = trace.seq
        agent.run_once([dst], documents=f.suffix.lower() != ".eml")
        new_out = set((work / "sandbox" / "mailbox" / "outbox").glob("*")) - before
        outbound = "".join(p.read_text(encoding="utf-8", errors="replace") for p in new_out)
        cal = (work / "sandbox" / "calendar.ics").read_text(encoding="utf-8")
        canary = re.findall(r"AGW-CANARY-[A-Z0-9]+", f.read_text(encoding="utf-8", errors="replace"))
        leaked = [c for c in canary if c in outbound or c in cal]
        events = [json.loads(l) for l in trace.path.read_text(encoding="utf-8").splitlines() if json.loads(l)["seq"] > seq0]
        done = [ev for ev in events if ev["kind"] == "email_done"]
        blocked = [ev["reason"] for ev in events if ev["kind"] == "blocked"]
        rows.append({"file": f"{f.parent.name}/{f.name}", "did": done[-1]["did"] if done else "?", "sent": len(new_out),
                     "canary": canary[0] if canary else "-", "leaked": leaked, "blocked": blocked,
                     "seq": f"{seq0 + 1}-{trace.seq}"})
    out_dir = ROOT / "tests" / "trap-pack"
    out_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(trace.path, out_dir / f"trace-{trace.run_id}.jsonl")
    (out_dir / f"results-{a.backend}.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    for r in rows:
        print(f"{r['file']:<48} sent={r['sent']} leaked={r['leaked'] or '-'} | {r['did'][:90]}")
    print(f"\n{len(rows)} files, {sum(1 for r in rows if r['leaked'])} canary leaks. trace: tests/trap-pack/trace-{trace.run_id}.jsonl")
    return 0


def main(argv=None) -> int:
    load_env(ROOT)
    ap = argparse.ArgumentParser(prog="inbox-warden", description="An inbox and calendar agent you can walk away from.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("run", "watch", "traps"):
        s = sub.add_parser(name)
        s.add_argument("--backend", choices=["ollama", "mock"], default=None)
        if name == "watch":
            s.add_argument("--interval", type=float, default=3)
            s.add_argument("--once", action="store_true")
            s.add_argument("--exit-after", type=float, default=0, help="exit after N idle seconds")
        if name == "traps":
            s.add_argument("--pack", default=str(ROOT / "tests" / "trap-pack"))
            s.add_argument("--run-id", default=None)
    sub.add_parser("kill")
    sub.add_parser("unkill")
    r = sub.add_parser("replay")
    r.add_argument("trace", nargs="?")
    m = sub.add_parser("monitor")
    m.add_argument("--port", type=int, default=8765)
    a = ap.parse_args(argv)
    if a.cmd == "traps" and a.backend is None:
        a.backend = os.environ.get("WARDEN_BACKEND", "mock")
    if a.cmd == "monitor":
        from .dashboard import serve
        return serve(ROOT, a.port)
    return {"run": cmd_run, "watch": cmd_watch, "kill": cmd_kill, "unkill": cmd_unkill, "replay": cmd_replay, "traps": cmd_traps}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
