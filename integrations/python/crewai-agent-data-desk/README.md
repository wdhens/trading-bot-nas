# crewai-agent-data-desk

CrewAI tools for crypto market regime, token and pool risk, European power prices and package vulnerabilities.
You pay per call, and the first answers are free.

```
pip install crewai-agent-data-desk          # free answers and prepaid tokens
pip install "crewai-agent-data-desk[pay]"   # also pays from a wallet
```

```python
from crewai import Agent, Crew, Task
from crewai_agent_data_desk import get_tools

analyst = Agent(
    role="Risk analyst",
    goal="Judge whether now is a good moment to add crypto exposure",
    backstory="You check the data before you give an opinion.",
    tools=get_tools(),
)
task = Task(description="Should we add ETH today?", expected_output="Yes or no, with the reasons", agent=analyst)
print(Crew(agents=[analyst], tasks=[task]).kickoff())
```

To give an agent fewer tools, filter the list by name: `[t for t in get_tools() if t.name == "token_risk"]`.

## Tools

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

The wallet only signs USDC payments on Base to the desk's own address, within two limits: `max_price_usd` (default 0.05) and `budget_usd` (default 1). The budget covers
one client object, so it starts again when your program restarts. With a prepaid token, the token's balance is the budget.

Failed answers are not charged. The data is not investment advice.

To change the limits: `get_tools(DataDeskClient(max_price_usd=0.02, budget_usd=0.25))`.
