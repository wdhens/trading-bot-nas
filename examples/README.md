# Copyable agents for the x402 data feeds

Each folder is a small standalone agent: copy it, set `X402_PRIVATE_KEY` (a small hot wallet with USDC on Base), run it.
The feeds behind these examples still work, but we are checking whether their sources' terms allow resale.

- `energy-agent`: cheapest time to charge an EV or run an appliance (EU power prices, ~$0.005)
- `risk-guard`: go/no-go gate for trading bots from the crypto regime feed (~$0.02)
- `dependency-gate`: CI check for vulnerable pinned packages (~$0.003 each)
Licence of the examples: MIT. Catalogue: https://strawberryking.synology.me/v1/feeds


Building with LangChain, CrewAI, the OpenAI Agents SDK, the Vercel AI SDK or elizaOS? See [`integrations`](../integrations).
