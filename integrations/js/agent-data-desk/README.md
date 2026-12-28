# agent-data-desk

Vercel AI SDK tools that check a token for red flags before a trade, and show what its owner can still do to it.
You pay per call, and the first answers are free.

## Try it free first

- **In a browser:** paste a token address into the [free token check](https://strawberryking.synology.me/check?src=a). It
  covers BNB Chain, Base, Ethereum, Solana and more. There is no account, and you don't connect a wallet.
- **In an MCP client:** add `https://strawberryking.synology.me/mcp` and use the free tool `check_token_or_pool`.

The answer names the red flags it found, such as an owner who can pause or upgrade the contract, or thin liquidity. It is
read from the blockchain. No red flags doesn't mean that a token is safe.

## Install

```
npm install agent-data-desk ai
```

```ts
import { generateText, isStepCount } from "ai";
import { dataDeskTools } from "agent-data-desk";

const { text } = await generateText({
  model: "openai/gpt-5",
  prompt: "Any red flags in 0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913 on Base?",
  tools: dataDeskTools(),
  stopWhen: isStepCount(5),
});
```

For one tool, pick it by name: `const { token_risk } = dataDeskTools()`. Run the tools on a server, not in a
browser, because the wallet key must stay private.

## Tools

| Tool | What it answers | Price |
|---|---|---|
| `token_check` | Are there red flags before I buy this token? | Free on BNB Chain, Base and more. The paid check is temporarily unavailable on BNB Chain |
| `token_risk` | Can this token be minted, paused, upgraded or blacklisted? | $0.01 |

The package also has tools for other data: package vulnerabilities, crypto markets, events and pools, and
any feed from the server's list. They still work, but we don't promote them until we have confirmed that the terms of
their sources allow resale.

Prices can change. The [catalogue](https://strawberryking.synology.me/v1/feeds) has the current ones.

## Paying

It works without an account or a key: the server gives each IP address 5 free answers. After that, set one of these:

- `X402_PRIVATE_KEY`: the key of a small, separate wallet with a little USDC on Base. Each answer is paid over
  [x402](https://www.x402.org). Never use your main wallet.
- `AGENT_DATA_DESK_TOKEN`: a prepaid token. $0.50 at `/v1/credit` buys $0.60 of calls.

The wallet only signs USDC payments on Base to the desk's own address, within two limits: `maxPriceUsd` (default 0.05) and `budgetUsd` (default 1). The budget covers
one client object, so it starts again when your program restarts. With a prepaid token, the token's balance is the budget.

Failed answers are not charged. The data is not investment advice.

To change the limits: `dataDeskTools({ maxPriceUsd: 0.02, budgetUsd: 0.25 })`. To call a feed yourself, use
`new DataDeskClient().get("/v1/token-risk", { token: "0x...", chain: "base" })`. The free token check is
`new DataDeskClient().freeCheck("0x...", "base")`. It is limited to about 6 new checks per hour for each IP address.

**Monthly plans on RapidAPI:** ECB exchange rates and software vulnerability checks (CVE, package, lockfile). Free for 100 calls a month, then $9 or $29 a month. [Agent Data Desk on RapidAPI](https://rapidapi.com/agentdatadesk/api/agent-data-desk-fx-and-security-data)
