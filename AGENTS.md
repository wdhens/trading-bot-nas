# AGENTS.md

Standing rules for AI agents and local models working in this repo.

## Hard limits
- Account balance must never go negative: size positions so losses cannot exceed equity.
- Risk-policy loss halts and caps stay in force. No strategy goes live without pre-registration, backtest and live-ops review.
- No fund moves outside the trading account without the owner's explicit go-ahead (agent-wallet top-ups count as fund moves).
- Never request or handle private keys or seed phrases.
- Do not circumvent venue geo-blocks.
- Payouts go to the owner's web3 wallet by preference. Loosened 2026-12-17 by the owner: fiat/card/PayPal-style payouts are allowed for faster income (Apify stays excluded; account/KYC steps and fund moves still need the owner).
- Keep the @AgentDataDesk identity separate from the owner's personal accounts.

## Release rules
- Several threads release pay-server versions: rebase on latest `main` and bump the version above it.
- Keep the landing page in sync with the available feeds on every feed release.
- Data licences must allow commercial reuse. New feeds must pass the evidence gate.
- `/v1/ask` must always earn enough per request to cover its own costs.
- Decisions need a two-source sanity check; on a mismatch do nothing and log it.
- Never skip, disable or quarantine a test to get green.

## Model routing
- Local models first: Ministral (default, general text, short analysis), Qwen 4 (long analysis), Gemma (creative), GPT-OSS (code and debugging; start prompts with `Reasoning: low`).
- Claude is for strategy, risk, QA and work the local models demonstrably cannot do.
- Every report names which model did the work.

## Storage
- Persistent data lives on the NAS. The laptop keeps nothing persistent.

## Reporting
- Scheduled jobs end as `done`, `blocked` or `exhausted` with a one-line note.
- Separate facts, assumptions and uncertainty.
