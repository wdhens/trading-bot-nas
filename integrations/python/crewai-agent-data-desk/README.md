# crewai-agent-data-desk

CrewAI tools that check a token for red flags before a trade, and show what its owner can still do to it.
You pay per call, and the first answers are free.

## Try it free first

- **In a browser:** paste a token address into the [free token check](https://strawberryking.synology.me/check?src=a). It
  covers BNB Chain, Base, Ethereum, Solana and more. There is no account, and you don't connect a wallet.
- **In an MCP client:** add `https://strawberryking.synology.me/mcp` and use the free tool `check_token_or_pool`.

The answer names the red flags it found, such as an owner who can pause or upgrade the contract, or thin liquidity. It is
read from the blockchain. No red flags doesn't mean that a token is safe.

## Install

```
pip install crewai-agent-data-desk          # free answers and prepaid tokens
pip install "crewai-agent-data-desk[pay]"   # also pays from a wallet
```

```python
from crewai import Agent, Crew, Task
from crewai_agent_data_desk import get_tools

analyst = Agent(
    role="Risk analyst",
    goal="Judge whether a token has red flags before we buy it",
    backstory="You check the data before you give an opinion.",
    tools=get_tools(),
)
task = Task(description="Does token 0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913 on Base have red flags?", expected_output="The red flags, with the reasons", agent=analyst)
print(Crew(agents=[analyst], tasks=[task]).kickoff())
```

To give an agent fewer tools, filter the list by name: `[t for t in get_tools() if t.name == "token_risk"]`.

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

To change the limits: `get_tools(DataDeskClient(max_price_usd=0.02, budget_usd=0.25))`.

**Monthly plans on RapidAPI:** ECB exchange rates and software vulnerability checks (CVE, package, lockfile). Free for 100 calls a month, then $9 or $29 a month. [Agent Data Desk on RapidAPI](https://rapidapi.com/agentdatadesk/api/agent-data-desk-fx-and-security-data)
