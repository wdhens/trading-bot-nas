# agent-data-desk

Tools that let an AI agent check a token for red flags before a trade, and see what its owner can still do to it.
You pay per call, and the first answers are free.

## Try it free first

- **In a browser:** paste a token address into the [free token check](https://strawberryking.synology.me/check?src=a). It
  covers BNB Chain, Base, Ethereum, Solana and more. There is no account, and you don't connect a wallet.
- **In an MCP client:** add `https://strawberryking.synology.me/mcp` and use the free tool `check_token_or_pool`.

The answer names the red flags it found, such as an owner who can pause or upgrade the contract, or thin liquidity. It is
read from the blockchain. No red flags doesn't mean that a token is safe.

## Install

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
print(Runner.run_sync(agent, "Any red flags in 0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913 on Base?").final_output)
```

Pydantic AI:

```python
from pydantic_ai import Agent
from agent_data_desk import get_functions

agent = Agent("openai:gpt-5", tools=get_functions())
```

There are separate packages for LangChain (`langchain-agent-data-desk`) and CrewAI (`crewai-agent-data-desk`).

## Check a token before your agent buys it

```python
from agent_data_desk import DataDeskClient

desk = DataDeskClient()
check = desk.free_check("0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913", "base")
print(check["decision"], check["reason"])
print(check["trade_test"])  # the result of a simulated buy and sale
```

This check is free and needs no account or key. New checks are limited to about 6 per hour for each IP address, so a
busy bot needs its own fallback. A result without red flags does not mean that a token is safe. The
[guide for the OpenAI Agents SDK](https://github.com/wdhens/trading-bot-nas/blob/main/integrations/guides/openai-agents-token-check.md)
shows how to make the check a hard rule for a buy tool.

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

The wallet only signs USDC payments on Base to the desk's own address, within two limits: `max_price_usd` (default 0.05) and `budget_usd` (default 1). The budget covers
one client object, so it starts again when your program restarts. With a prepaid token, the token's balance is the budget.

Failed answers are not charged. The data is not investment advice.

To change the limits, or to call a feed yourself:

```python
from agent_data_desk import DataDeskClient, get_functions

desk = DataDeskClient(max_price_usd=0.02, budget_usd=0.25)
tools = get_functions(desk)
risk = desk.get("/v1/token-risk", {"token": "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913", "chain": "base"})["data"]
```

**Monthly plans on RapidAPI:** ECB exchange rates and software vulnerability checks (CVE, package, lockfile). Free for 100 calls a month, then $9 or $29 a month. [Agent Data Desk on RapidAPI](https://rapidapi.com/agentdatadesk/api/agent-data-desk-fx-and-security-data)
