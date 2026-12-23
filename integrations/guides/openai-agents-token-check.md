# Make an OpenAI agent check a token before it buys

An agent that can buy tokens can also buy a trap. You can tell the model to check first, but a model can skip a step.
This guide puts the check inside the buy tool, so no purchase happens without it.

It uses the [OpenAI Agents SDK](https://openai.github.io/openai-agents-python/) and
[`agent-data-desk`](https://pypi.org/project/agent-data-desk/). The first 5 answers are free and need no account.

```
pip install openai-agents "agent-data-desk[pay]>=0.1.1"
```

## The code

```python
from agents import Agent, Runner, function_tool
from agent_data_desk import DataDeskClient, DataDeskError

desk = DataDeskClient(max_price_usd=0.01, budget_usd=0.25)


def swap(token: str, chain: str, usd: float) -> str:
    return f"Bought ${usd} of {token} on {chain}"  # your own swap code goes here


@function_tool
def buy_token(token: str, chain: str, usd: float) -> str:
    """Buy a token. The token is checked for red flags first, and the purchase is refused if any are found.

    Args:
        token: Contract address: 0x and 40 hex characters.
        chain: Chain name, such as base or ethereum.
        usd: Amount to spend in US dollars.
    """
    try:
        answer = desk.get("/v1/token-check", {"token": token, "chain": chain})["data"]["answer"]
    except DataDeskError as exc:
        return f"Not bought: the check failed ({exc})"
    if answer["decision"] != "NO_MATERIAL_RED_FLAGS_DETECTED":
        return f"Not bought: {answer['decision']}. {answer['reason']}"
    return swap(token, chain, usd)


agent = Agent(
    name="Trader",
    instructions="Buy only what the user asks for. If a purchase is refused, say why and do not try again.",
    tools=[buy_token],
)

if __name__ == "__main__":
    print(Runner.run_sync(agent, "Buy $5 of 0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913 on Base").final_output)
```

Set `OPENAI_API_KEY` to run it. The `swap` function only returns a text, so nothing is really bought.

## What the four decisions mean

| Decision | What the code above does |
|---|---|
| `NO_MATERIAL_RED_FLAGS_DETECTED` | Buys |
| `CAUTION` | Refuses. You could ask a person instead |
| `INSUFFICIENT_DATA` | Refuses, because unknown is not good news |
| `AVOID` (we show it as "High risk found"; the field `finding` says `HIGH_RISK_FOUND`) | Refuses |

If the check itself fails, the tool refuses too.

## What the check cannot do

- It never says that a token is safe. The answer lists what was not checked, in `not_run`.
- A new token can change within minutes: its maker can take the money out of the pool right after a clean result. Keep
  the amount small and check again before every purchase.
- It works for tokens on EVM chains. It is not investment advice.

## Paying after the free answers

A check costs about $0.005. Set `X402_PRIVATE_KEY` to the key of a small, separate wallet with a little USDC on Base, or
`AGENT_DATA_DESK_TOKEN` to a prepaid token. Never use your main wallet. In the code above, the client refuses any answer
over $0.01 and stops after $0.25. The [package page](https://pypi.org/project/agent-data-desk/) has the details.

To look at a token yourself, use the [free token check](https://strawberryking.synology.me/check?src=a) in a browser.
