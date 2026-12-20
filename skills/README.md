# Agent skills

## agent-data-desk

Teaches a coding agent how to discover and pay for the Agent Data Desk x402 data feeds (DeFi and crypto state, Dutch and EU power prices, security advisories).

Install with the open skills installer:

```
npx skills add wdhens/trading-bot-nas --skill agent-data-desk
```

Or copy `skills/agent-data-desk/` into your agent's skills folder (for example `.claude/skills/`). The skill is a single `SKILL.md` with `name` and `description` frontmatter. The live catalogue at `/v1/feeds` is the source of truth for routes and prices.
