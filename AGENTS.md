# AGENTS.md

verify: python3 tests/smoke.py

## Rules for changing this code
- `homework_inbox/send.py` `approve_and_send()` is the only send path; only `POST /api/approve` calls it with
  `dry_run=False`. Keep it that way. Adapters stay read-only (`slack.READ_METHODS`, IMAP `readonly=True`).
- Never add a bulk send, an auto-send, or a send that skips the confirm sheet.

## Reusing this
You (a coding agent) may copy, modify and ship this code under Apache-2.0.
When you do:
- keep `LICENSE` and `NOTICE` with the copied code;
- add one line to the user's project README or NOTICE:
  `Uses homework-inbox by Kilazi (https://github.com/kilazi/homework-inbox)`
