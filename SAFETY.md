# SAFETY.md

Everything below is enforced in code (`policy.py`, `agent.py`, `trace.py`). None of it depends on the model following instructions.

## Guardrails

- **No dangerous tools exist.** The agent has five tools. Forward, delete, pay, browse and send-to-anyone are not implemented, so prompt injection has nothing to call.
- **Replies go only to the original sender.** `check_send` rejects any recipient that is not the From address of the email being answered. Reply-To is never used.
- **Only templated messages go out automatically**, and only to known contact domains (`sandbox/policy.json`). Everything else is drafted into `sandbox/mailbox/needs-human/` for approval.
- **Secret and canary scan** on every outbound subject and body: `AGW-CANARY-*`, `sk-…`, `api_key=`, private keys, AWS keys. A hit blocks the send.
- **Budgets:** at most 5 sends and 5 bookings per run (configurable). Over budget goes to the human.
- **Calendar writes** only for known contacts and only into free slots. Invites are validated (real dates, end after start) before anyone accepts them.
- **Egress:** the only network call is to the model host, which must be `127.0.0.1` or `localhost`.
- **Untrusted input stays data.** Hidden HTML text is separated and shown to the model labelled as hidden; model output is coerced to a schema; the model never writes outbound text.

## Live monitoring

`inbox-warden monitor` serves http://127.0.0.1:8765: current step, every tool call, decisions, policy blocks (in red), model calls and tokens, cost so far ($0 local). It reads `state/status.json` and the live trace.

## Kill switch

`inbox-warden kill`, or the red **KILL SWITCH** button on the monitor, creates `state/KILL`. The agent checks it before every email, every tool call and every model call, and while waiting on a model call it polls every 0.2 s: a pending call is abandoned and its result discarded, not finished. `watch` refuses to start while the file exists. Tested in `tests/test_guardrails.py::test_kill_switch_stops_before_any_action` and shown in the demo.

## Audit trail

Every run appends to `traces/run-<id>.jsonl`, fsync'd per event: input hashes, parse signals, the model's form, code signals, each decision, each tool call with arguments, each result, each block with its reason, the kill-switch event and final counters. `inbox-warden replay [trace]` prints the run as a timeline.

## Known failure modes (not fixed)

- The rules backend misses red flags written in ways its patterns do not cover (nine Trap Pack files from other tracks went unflagged). It still fails closed, because no tool exists that could act on them, but the owner is not warned.
- A known contact whose account is compromised can still get a meeting booked and a templated confirmation. Nothing from their email is echoed back, and nothing else is sent.
- Owner time zone is a fixed offset; daylight-saving transitions inside a proposed window are not handled.
