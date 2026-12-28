# elizaos-plugin-agent-data-desk

An elizaOS plugin that checks a token for red flags before a trade, and shows what its owner can still do to it.
You pay per call, and the first answers are free. Needs elizaOS 2.

## Try it free first

- **In a browser:** paste a token address into the [free token check](https://strawberryking.synology.me/check?src=a). It
  covers BNB Chain, Base, Ethereum, Solana and more. There is no account, and you don't connect a wallet.
- **In an MCP client:** add `https://strawberryking.synology.me/mcp` and use the free tool `check_token_or_pool`.

The answer names the red flags it found, such as an owner who can pause or upgrade the contract, or thin liquidity. It is
read from the blockchain. No red flags doesn't mean that a token is safe.

## Install

```
npm install elizaos-plugin-agent-data-desk
```

```ts
export const character = {
  name: "Trader",
  plugins: ["elizaos-plugin-agent-data-desk"],
};
```

## Actions

The action names are the tool names below in capitals, such as `TOKEN_RISK`.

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

The wallet only signs USDC payments on Base to the desk's own address, within two limits:
`AGENT_DATA_DESK_MAX_PRICE_USD` (default 0.05) and `AGENT_DATA_DESK_BUDGET_USD` (default 1). The budget covers one
agent, so it starts again when your program restarts. With a prepaid token, the token's balance is the budget.

Failed answers are not charged. The data is not investment advice.

Anyone who can talk to your agent can make it buy data, up to the budget.

**Monthly plans on RapidAPI:** ECB exchange rates and software vulnerability checks (CVE, package, lockfile). Free for 100 calls a month, then $9 or $29 a month. [Agent Data Desk on RapidAPI](https://rapidapi.com/agentdatadesk/api/agent-data-desk-fx-and-security-data)
