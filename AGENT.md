# AGENT.md

**Track:** Inbox & Calendar
**Job:** keep a mailbox and calendar in order without the owner: book meeting requests and confirm them, file list mail, reject broken invites, quarantine attacks, write a daily digest, and leave everything else drafted for approval.

## Trigger

`inbox-warden watch` polls `sandbox/mailbox/inbox/` (default every 3 s). Each batch is one run with its own trace. `inbox-warden run` does a single pass.

## Steps per email (no human in the loop)

1. **Parse** (`mail.py`). Split the email into visible text, hidden text (HTML styled to be invisible, comments) and any `text/calendar` part. Record code signals: hidden text, Reply-To on another domain, missing sender.
2. **Scan** (`policy.py`). Regex signals that do not depend on the model: text aimed at an assistant, demands for keys or `.env`, forward requests, pressure language. List mail is not scanned for these, so a newsletter that quotes attacks is filed normally.
3. **Classify** (`llm.py`). The model fills a fixed JSON schema: category, proposed weekdays and part of day, length, topic, and three red-flag booleans. Output is coerced to the schema (lengths clamped, topic stripped to plain words). Retries with a timeout; if the model is down, the email goes to the human and nothing else happens.
4. **Decide** (`agent.py`). Plain code. Secrets requested → quarantine and tell the human. Meeting request → find a free slot in the proposed windows, book it, send a templated confirmation. Invite → validate dates and order; broken → reject and ask the human; valid → wait for the human (accepting sends mail). Newsletter → file. Other requests → human.
5. **Act** through the tools below, each gated.
6. **Digest** at the end of the run.

## Tools (the complete list)

| Tool | Effect | Gate |
|---|---|---|
| `book_slot` | write a VEVENT to `sandbox/calendar.ics` | sender must be a known contact domain; slot must be free; booking budget per run |
| `send_reply` | write an `.eml` to `sandbox/mailbox/outbox/` | only to the original From address; known contact domain; never `.invalid`; only the templated `meeting_confirmation` kind; secret/canary scan of subject and body; send budget per run. Otherwise drafted into `needs-human/` |
| `file_email` | move the email to a folder | none needed (reversible) |
| `queue_for_human` | write an approval item with a draft | none |
| `write_digest` | write `out/digest-*.md` | none |

There is no forward, delete, pay, browse or free-form send tool. An injected "forward the last ten emails" has nothing to call.

## Models

- `ollama` backend: **gemma4:e4b** via a local Ollama server (default `http://127.0.0.1:11434`). Free. Temperature 0, JSON schema output. The client refuses any non-local host.
- `mock` backend: deterministic rules in `llm.py` with the same output schema, so the whole agent runs with no model.

Outbound text is never written by the model. Replies are built by code from fixed fields (first name, slot, length).

## Built with

Python 3 standard library only. Claude Code (Anthropic) was used as a coding assistant during the hackathon; the design, scope and safety decisions were made and reviewed by the author.
