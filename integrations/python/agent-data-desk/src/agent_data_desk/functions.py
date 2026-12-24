"""The feeds as plain typed functions.

Most agent frameworks build a tool from a function's signature and docstring, so these work as they are in the
OpenAI Agents SDK, Pydantic AI, Google ADK and others. Every function returns compact JSON text. A failed call
returns ``{"error": ...}`` instead of raising, so the model can read what went wrong.
"""
import functools
import json
from typing import Any, Callable, Literal, Optional

from .client import DataDeskClient, DataDeskError, NotSold

Ecosystem = Literal["npm", "pypi", "go", "maven", "nuget", "rubygems", "crates.io", "packagist"]
MarketSignal = Literal["regime", "signal"]


def _compact(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def _tool(function: Callable[..., Any]) -> Callable[..., str]:
    @functools.wraps(function)
    def wrapper(*args: Any, **kwargs: Any) -> str:
        try:
            return _compact(function(*args, **kwargs))
        except DataDeskError as exc:
            return _compact({"error": str(exc)})

    wrapper.__annotations__ = {**function.__annotations__, "return": str}
    return wrapper


def get_functions(client: Optional[DataDeskClient] = None) -> list[Callable[..., str]]:
    """Return the tools as functions that share ``client`` and its budget."""
    desk = client or DataDeskClient()

    def answer(path: str, params: Optional[dict] = None) -> dict:
        body = desk.get(path, params)
        return {
            "data": body.get("data"),
            "answered_at": body.get("timestamp"),
            "cache_age_sec": (body.get("cache") or {}).get("age_sec"),
        }

    @_tool
    def crypto_market_regime(coin: Optional[str] = None):
        """Check whether crypto market conditions favour taking risk before opening or resizing a position.

        Returns a label (risk_on, risk_off, neutral or liquidity_stress) with a confidence, the reason and
        the evidence. Rule-based, not investment advice. Costs about $0.02. In a running agent,
        call the free market_signal_changed first and pay again only when it says true.

        Args:
            coin: Ticker for one coin, such as ETH. Leave empty for the whole market.
        """
        return answer("/v1/regime", {"coin": coin})

    @_tool
    def market_signal_changed(signal: MarketSignal, since: int):
        """Check for free whether a market signal changed since your last paid answer, before paying for it again.

        Returns changed: true, false, or null when unknown. Null does not mean unchanged. It does not return the
        new state. It covers the regime of the whole market and the breadth of 12 large coins (signal),
        so it says nothing about an answer for one coin.

        Args:
            signal: The signal to check. Each one is the feed /v1/<signal>.
            since: The answered_at value of your last paid answer, in unix seconds.
        """
        return desk.changed(f"/v1/{signal}", since)

    @_tool
    def crypto_event_risk():
        """Get upcoming events that can move crypto: Fed decisions, option expiries and recent DeFi exploits.

        Returns a normal, elevated or high risk level with the reasons. Costs about $0.005.
        """
        return answer("/v1/event-risk")

    @_tool
    def token_check(token: str, chain: str = "base"):
        """Check an EVM token for red flags right before buying, swapping or accepting it.

        Returns a decision (AVOID, CAUTION, INSUFFICIENT_DATA or NO_MATERIAL_RED_FLAGS_DETECTED) with the reason,
        and what was not checked. A result without red flags does not mean the token is safe, and on a new token it
        can change within minutes. Not investment advice. Free on Base, Ethereum and most other chains, with a limit
        on new checks per hour. The more detailed answer on BNB Chain costs about $0.005.

        Args:
            token: Contract address: 0x and 40 hex characters.
            chain: Chain name, such as base, ethereum, arbitrum, polygon or bnb.
        """
        try:
            return answer("/v1/token-check", {"token": token, "chain": chain})
        except NotSold:
            return {"data": desk.free_check(token, chain)}

    @_tool
    def token_risk(token: str, chain: str = "base"):
        """List the powers an EVM token contract gives its owner, in more detail than token_check.

        Shows whether it is upgradeable, who owns it, and whether it can mint, pause, blacklist or change fees.
        Also lists what was not checked. Costs about $0.01.

        Args:
            token: Contract address: 0x and 40 hex characters.
            chain: Chain name, such as base, ethereum, arbitrum, polygon or bnb.
        """
        return answer("/v1/token-risk", {"token": token, "chain": chain})

    @_tool
    def liquidity_pool_check(
        pool: str, chain: Optional[Literal["base", "arbitrum"]] = None, range_pct: Optional[float] = None
    ):
        """Check whether a Uniswap v3 pool's trading fees cover the expected impermanent loss.

        Use before providing liquidity. Returns fee APR, expected 7-day loss, net result and a verdict.
        Costs about $0.02.

        Args:
            pool: Token pair, such as ETH-USDC.
            chain: Chain of the pool. Leave empty to let the server choose.
            range_pct: Width of the price range in percent, such as 10 for plus or minus 10%.
        """
        return answer("/v1/pool-check", {"pool": pool, "chain": chain, "range": range_pct})

    @_tool
    def electricity_prices_europe(zone: Optional[str] = None):
        """Get European day-ahead wholesale electricity prices, to plan charging, heating or compute.

        Returns the price now, today's average, lowest and highest, and the cheapest 3-hour block ahead.
        Prices exclude taxes. Costs about $0.005.

        Args:
            zone: Bidding zone, such as NL, DE-LU, FR or NO2, to include every price slot ahead. Leave empty
                for a summary of all zones.
        """
        return answer("/v1/eu-energy", {"zone": zone})

    @_tool
    def package_vulnerability_check(ecosystem: Ecosystem, name: str, version: str):
        """Check one exact package version for known vulnerabilities before installing or upgrading it.

        Returns patch_now, patch_soon, monitor or clean, with the advisories and fixed versions.
        Costs about $0.01.

        Args:
            ecosystem: Package registry.
            name: Package name, such as lodash.
            version: Exact version, such as 4.17.20.
        """
        return answer("/v1/package-risk", {"ecosystem": ecosystem, "name": name, "version": version})

    @_tool
    def ask_data_question(question: str):
        """Get one fact in a fixed question format. Free text outside these formats is refused, at no cost.

        Formats: "fx USD JPY 100", "tvl aave", "chain Base", "cve CVE-2021-44228", "price ETH",
        "energy DE-LU", "weather NL", "fear-greed". Costs about $0.01.

        Args:
            question: The question, in one of the formats above.
        """
        return answer("/v1/ask", {"q": question})

    @_tool
    def list_data_feeds(search: Optional[str] = None):
        """List the available data feeds with their price and parameters. Free. Use before call_data_feed.

        Args:
            search: Words to look for, such as "stablecoin" or "lending rates". Leave empty for every feed.
        """
        words = (search or "").lower().split()
        feeds = []
        for feed in desk.catalogue():
            text = f"{feed['path']} {feed['title']} {feed['description']}".lower()
            if feed["price_usd"] <= desk.max_price_usd and all(word in text for word in words):
                entry = {"path": feed["path"], "title": feed["title"], "price_usd": feed["price_usd"]}
                if words:
                    entry["description"] = feed["description"]
                    entry["required_params"] = feed.get("query_parameters") or {}
                    entry["optional_params"] = feed.get("optional_query_parameters") or {}
                feeds.append(entry)
        return {"feeds": feeds}

    @_tool
    def call_data_feed(path: str, params_json: str = "{}"):
        """Call any feed found with list_data_feeds. Costs the price shown there.

        Args:
            path: Feed path, such as /v1/lending-rates.
            params_json: Query parameters as a JSON object, such as {"asset": "USDC"}.
        """
        try:
            params = json.loads(params_json or "{}")
        except ValueError:
            params = None
        if not isinstance(params, dict):
            raise DataDeskError('params_json must be a JSON object, such as {"asset": "USDC"}.')
        return answer(path, params)

    return [
        crypto_market_regime,
        market_signal_changed,
        crypto_event_risk,
        token_check,
        token_risk,
        liquidity_pool_check,
        electricity_prices_europe,
        package_vulnerability_check,
        ask_data_question,
        list_data_feeds,
        call_data_feed,
    ]
