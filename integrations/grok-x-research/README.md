# Grok X research

Small stdlib-only client for xAI's Responses API with the `x_search` tool. It turns Grok's
X access into repeatable jobs: daily reply-target scout, account discovery, and analysis of
comparable accounts. Prompts come from `/mnt/project-files/stack/GROK_PROMPTS.md`.

## Setup (owner, once)
1. Create an API key at console.x.ai and add a small prepaid balance (start with $5-10).
2. Store it as `XAI_API_KEY` on the machine that runs the job (laptop shell env or NAS task
   environment). Never paste it into chat or commit it. Set a monthly spend limit in the console.
3. The Claude cloud sandbox must allow the host `api.x.ai`, or run the script on the laptop/NAS.

## Cost (docs.x.ai pricing, checked 2026-12-22)
grok-4.3: $1.25 in / $2.50 out per 1M tokens. X Search: $5 per 1k posts, $10 per 1k profiles
returned. One daily scout is roughly $0.05-0.30; about $2-9 a month. `--max-usd` warns on
overrun and every run is logged to `grok_spend.jsonl`.

## Use
    python3 grok_x.py daily --out daily.md
    python3 grok_x.py similar --handles a,b,c
    python3 grok_x.py ask "who replied to x402 pricing threads this week?"

Status: written against the documented API shape, NOT yet run live (no key, host blocked in
the sandbox). First live run must check the response parsing and the cost estimate.
