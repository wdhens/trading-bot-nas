# Copyable agents for the x402 data feeds

Each folder is a small standalone agent: copy it, set `X402_PRIVATE_KEY` (a small hot wallet with USDC on Base), run it.
The feeds behind these examples can change; the catalogue below is always current.

- `energy-agent`: stopped. The power price feeds it used are no longer for sale (December 2026); the code stays as an example
- `dependency-gate`: CI check for vulnerable pinned packages (~$0.003 each)
Licence of the examples: MIT. Catalogue: https://strawberryking.synology.me/v1/feeds


Building with LangChain, CrewAI, the OpenAI Agents SDK, the Vercel AI SDK or elizaOS? See [`integrations`](../integrations).
