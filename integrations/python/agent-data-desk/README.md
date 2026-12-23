# agent-data-desk

Data tools for AI agents: a token check before a trade, crypto market regime, pool risk, European power prices and package
vulnerabilities. You pay per call, and the first answers are free.

```
pip install agent-data-desk          # free answers and prepaid tokens
pip install "agent-data-desk[pay]"   # also pays from a wallet
```

The tools are plain typed functions, so they work in frameworks that build tools from functions.

OpenAI Agents SDK:

```python
from agents import Agent, Runner, function_tool
from agent_data_desk import get_functions

agent = Agent(name="Trader", tools=[function_tool(f) for f in get_functions()])
print(Runner.run_sync(agent, "Is this a good moment to open an ETH position?").final_output)
```

Pydantic AI:

```python
from pydantic_ai import Agent
from agent_data_desk import get_functions

agent = Agent("openai:gpt-5", tools=get_functions())
```

There are separate packages for LangChain (`langchain-agent-data-desk`) and CrewAI (`crewai-agent-data-desk`).

## See an example first

Six answers, each $0.005 per call. The examples are free and open in a browser.

| Question | Example |
|---|---|
| How is DeFi's total value moving, and where to? | [defi](https://strawberryking.synology.me/v1/defi/preview?src=a) |
| Which events can move crypto soon? | [event-risk](https://strawberryking.synology.me/v1/event-risk/preview?src=a) |
| Is gas cheap or expensive now? | [gas-pulse](https://strawberryking.synology.me/v1/gas-pulse/preview?src=a) |
| What does power cost in the Netherlands today? | [nl-today](https://strawberryking.synology.me/v1/nl-today/preview?src=a) |
| Is the crypto market rising broadly? | [signal](https://strawberryking.synology.me/v1/signal/preview?src=a) |
| Does this token have red flags? | [token-check](https://strawberryking.synology.me/v1/token-check/preview?src=a) |

`desk.get("/v1/defi")` gets the current answer, with the client shown below.

## Check a token before your agent buys it

```python
from agent_data_desk import DataDeskClient

desk = DataDeskClient()
check = desk.get("/v1/token-check", {"token": "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913", "chain": "base"})["data"]
print(check["answer"]["decision"], check["answer"]["reason"])
```

You can try the same check in a browser for free: [token check](https://strawberryking.synology.me/check?src=a). The
[guide for the OpenAI Agents SDK](https://github.com/wdhens/trading-bot-nas/blob/main/integrations/guides/openai-agents-token-check.md)
shows how to make the check a hard rule for a buy tool.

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

To change the limits, or to call a feed yourself:

```python
from agent_data_desk import DataDeskClient, get_functions

desk = DataDeskClient(max_price_usd=0.02, budget_usd=0.25)
tools = get_functions(desk)
regime = desk.get("/v1/regime", {"coin": "ETH"})["data"]
```
