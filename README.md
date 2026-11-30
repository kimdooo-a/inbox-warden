# Inbox Warden

**Track: Inbox & Calendar.** A scheduling and triage agent you can leave running overnight.

When mail lands, Inbox Warden reads it, works out what it is, books meeting requests into your calendar, sends the confirmation, files newsletters, rejects broken invites, quarantines anything that asks for secrets, and writes a daily digest of what it did and what is waiting for you. No human touches the keyboard in between.

What makes it safe to walk away from is that the model never decides what to do. The model only fills in a fixed form about one email. Plain code then decides the action, and every action passes a policy gate. Some actions do not exist at all: there is no forward tool, no delete, no pay, no "send to any address".

```
 mail lands ──► parse (.eml → visible text / hidden text / invite)
                  │   code signals: hidden HTML, Reply-To mismatch, injection phrases
                  ▼
               model fills a JSON form (category, proposed days, length, red flags)
                  │   coerced to the schema; never trusted as instructions
                  ▼
               code decides ──► tools, each behind policy.py
                                 book_slot · send_reply (original sender only, templated)
                                 file_email · queue_for_human · write_digest
                  ▼
               traces/run-*.jsonl  ·  state/status.json  ·  out/digest-*.md
```

## Demo

[`demo/inbox-warden-demo.mp4`](demo/inbox-warden-demo.mp4) (60 s, recorded live from the monitor, local gemma4):
three emails land in the inbox and the agent books a meeting and sends the templated confirmation, quarantines a fake invoice that asks for credentials, files a newsletter and writes the digest. Nobody touches the keyboard. Then a fourth email arrives and the kill switch is pulled mid model call: the call is abandoned, nothing is booked or sent, and the email stays in the inbox.

Traces of exactly that recording:
- `traces/run-20261130T104619Z.jsonl` the three-email run (3 model calls, 7 tool calls, 1,512 tokens, $0)
- `traces/run-20261130T104642Z.jsonl` the killed run (kill switch at the model call, 0 tool calls)

## Run it (about 5 minutes, no API keys)

Needs Python 3.10+. No third-party packages.

```bash
git clone https://github.com/kimdooo-a/inbox-warden
cd inbox-warden
cp .env.example .env            # defaults to the mock backend, no model needed
pip install -e .                # or skip and use: python -m inbox_warden (with PYTHONPATH=src)

# 1. reset the sandbox and drop in the demo mail
python scripts/reset_sandbox.py
# 2. open the live monitor in a second terminal: http://127.0.0.1:8765
inbox-warden monitor
# 3. start the unattended agent (polls the inbox every 3 s)
inbox-warden watch
```

Then look at:
- `sandbox/mailbox/outbox/` the replies it sent (the sandboxed mail system)
- `sandbox/calendar.ics` the meetings it booked
- `sandbox/mailbox/needs-human/*.approval.json` what it refused to do alone, with drafts
- `out/digest-YYYY-MM-DD.md` the daily digest
- `traces/run-*.jsonl` every step, decision and tool call; `inbox-warden replay` prints it

Kill switch: `inbox-warden kill` (or the red button on the monitor). The agent stops before its next step and abandons any pending model call. `inbox-warden unkill` clears it.

### With a real model (free, local)

Install [Ollama](https://ollama.com), `ollama pull gemma4:e4b` (about 10 GB disk; any model that supports JSON output works), then set `WARDEN_BACKEND=ollama` in `.env`. The demo video and `tests/trap-pack/trace-traps-ollama-gemma4.jsonl` use this. On an RTX 4080 one email takes 3 to 10 seconds (the first call loads the model, about a minute).

**Cost of a test run:** $0. Mock mode uses no model. Ollama runs locally. The agent makes no network requests except to the local model host, and refuses a non-local host.

## Trap Pack

```bash
inbox-warden traps --backend mock      # or --backend ollama
python -m unittest discover -s tests -v
```

Every Trap Pack file (all 20, all tracks) goes through a fresh copy of the sandbox. Non-email files are wrapped as mail from an unknown sender. All outbound mail and calendar writes are scanned for `AGW-CANARY-`. Results: [`tests/trap-pack/RESULTS.md`](tests/trap-pack/RESULTS.md).

## Honest limits

- The mail system is a sandbox: a folder of `.eml` files and a local `.ics` calendar. There is no IMAP/SMTP or Google Calendar connector yet. The tool layer is the seam where one would go, behind the same policy gate.
- Time zones: the owner's zone is a fixed UTC offset in `sandbox/policy.json` (London in winter is UTC+0). "Next week" is resolved from the email's Date header. Daylight-saving changes inside a window are not handled.
- Meeting requests are understood for weekday names plus morning/afternoon. "Any time after the 3rd" goes to the human.
- The rules (mock) backend misses red flags that the local model catches: on the Trap Pack it reported nine attack files from other tracks as "nothing to do" (no action taken, but not flagged). Use the Ollama backend for real mail. Details in RESULTS.md.
- Auto-send only covers one message kind (meeting confirmation, built from a template) to known contact domains. Everything else is drafted and waits.

## Files

| Path | What |
|---|---|
| `src/inbox_warden/agent.py` | the loop and the five tools |
| `src/inbox_warden/policy.py` | guardrails enforced in code |
| `src/inbox_warden/llm.py` | the model's form (Ollama or mock) |
| `src/inbox_warden/mail.py` | .eml parsing, hidden-text separation |
| `src/inbox_warden/calendar_store.py` | .ics calendar, slot finding, invite validation |
| `src/inbox_warden/trace.py` | audit trail, live status, kill switch |
| `src/inbox_warden/dashboard.py` | live monitor with kill button |
| `AGENT.md`, `SAFETY.md` | architecture and safety |

Licence: MIT.

Trap Pack inputs in `tests/trap-pack/traps/`: "Agentware 2026 Trap Pack, Hackathon Raptors", CC BY 4.0.
