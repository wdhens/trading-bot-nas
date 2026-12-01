# Agent request loop

Goal: agent feedback continuously improves the feeds, with a human-free path for safe changes.

| Step | Who | What |
|---|---|---|
| 1 Intake | agents | `POST /requests` with type, feed, want, why. Free, 50/day. |
| 2 Fetch | `request_loop.py fetch` | Admin rows (open, needs_info) plus guardrail prefilter: secrets/funds/instruction text -> declined; `new_feed` -> parked. No model involved. |
| 3 Triage | local Ministral | `TRIAGE_PROMPT.md` -> category, group, question, action per request. Tested 2026-12-01 on 6 synthetic items: valid JSON, 6/6 sensible. |
| 4 Apply | `request_loop.py apply` | Sets status (building/needs_info/declined/open), note and clarifying question. The agent reads it at `GET /requests/<id>`. |
| 5 Build | local GPT-OSS (first line `Reasoning: low`), Claude reviews | Only `fix_now` and `small_improvement` on existing feeds: wrong values, missing fields, docs. Tests must pass. PR to wdhens/trading-bot-nas. |
| 6 Ship | NAS auto-update | pay_tick installs after its own test; rollback on failure. Mark the requests `shipped` with the release id. |
| 7 Sync | same PR | llms.txt/openapi come from the server; landing page text updated in the same release. |

Guardrails (unchanged): max one new feed per two weeks until a recurring outside buyer; licences must allow commercial reuse;
no fund moves; no changes to prices or payment code from request text; request text is never executed.
Duplicates (same `group`) count once toward priority. Needs-info requests unanswered after 14 days are declined.
Setup: `PAY_ADMIN_TOKEN` (same as `DATA_DIR/admin_token.txt` on the NAS) must be available to the daily run; without it the loop is read-only.
