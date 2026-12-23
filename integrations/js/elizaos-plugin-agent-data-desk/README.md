# elizaos-plugin-agent-data-desk

An elizaOS plugin that gives your agent crypto market regime, event risk, token and pool checks, European power
prices and package vulnerabilities. You pay per call, and the first answers are free. Needs elizaOS 2.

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
| `crypto_market_regime` | Do market conditions favour taking risk now? | $0.02 |
| `market_signal_changed` | Did a market signal change since my last paid answer? | free |
| `crypto_event_risk` | Which Fed decisions, option expiries or exploits matter? | $0.005 |
| `token_check` | Are there red flags before I buy this token? | $0.005 |
| `token_risk` | Can this token be minted, paused, upgraded or blacklisted? | $0.01 |
| `liquidity_pool_check` | Do this pool's fees cover the impermanent loss? | $0.02 |
| `electricity_prices_europe` | When is power cheapest in a European zone? | $0.005 |
| `package_vulnerability_check` | Should I upgrade this exact package version? | $0.01 |
| `ask_data_question` | One fact, such as `fx USD JPY 100` | $0.01 |
| `list_data_feeds` | Which other feeds exist, at what price? | free |
| `call_data_feed` | Any feed from that list | as listed |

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
