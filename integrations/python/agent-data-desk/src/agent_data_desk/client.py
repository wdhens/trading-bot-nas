"""HTTP client for the Agent Data Desk feeds, with spending limits.

How a call is paid, in this order:
1. ``AGENT_DATA_DESK_TOKEN``: a prepaid credit or pass token, sent as a bearer token.
2. ``X402_PRIVATE_KEY``: a small hot wallet with USDC on Base; each answer is paid over x402.
3. Neither: the server's free trial (a few answers per IP address), then ``PaymentRequired``.

A wallet only ever signs a payment that is USDC on Base, goes to the desk's own address, costs at most
``max_price_usd`` and fits in what is left of ``budget_usd``.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from decimal import Decimal
from typing import Any, Mapping

import requests

__version__ = "0.1.14"

BASE_URL = "https://strawberryking.synology.me"
NETWORK = "eip155:8453"
USDC = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"
PAY_TO = "0xc9eebecb1d0aff4fb2b9978516e075a33639892c"
_PATH = re.compile(r"/v1/[a-z0-9-]+(?:/[a-z0-9-]+)*")
_CATALOGUE_TTL_SEC = 3600


class DataDeskError(Exception):
    """The call failed. ``str(error)`` is safe to show to a model."""


class PaymentRequired(DataDeskError):
    """The free trial is used up and no wallet or token is set."""


class NotSold(DataDeskError):
    """The full answer is not sold for this token's chain. Nothing was charged. Use ``free_check`` instead."""


class BudgetExceeded(DataDeskError):
    """The price is above ``max_price_usd``, or the rest of ``budget_usd`` is too small."""


class DataDeskClient:
    """Calls the feeds. One client holds one budget; share it between tools and threads."""

    def __init__(
        self,
        private_key: str | None = None,
        token: str | None = None,
        *,
        max_price_usd: float = 0.05,
        budget_usd: float = 1.00,
        base_url: str = BASE_URL,
        timeout: float = 30,
        source: str = "python",
    ) -> None:
        self._token = token or os.getenv("AGENT_DATA_DESK_TOKEN")
        self._key = private_key or os.getenv("X402_PRIVATE_KEY")
        self.max_price_usd = Decimal(str(max_price_usd))
        self.budget_usd = Decimal(str(budget_usd))
        self._signed_usd = Decimal(0)
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._user_agent = f"add-{source}/{__version__}"
        self._lock = threading.Lock()
        self._payer: Any = None
        self._catalogue: tuple[float, list[dict[str, Any]]] | None = None

    @property
    def signed_usd(self) -> float:
        """Total of the wallet payments signed by this client. An upper bound: failed answers are not charged."""
        return float(self._signed_usd)

    def catalogue(self) -> list[dict[str, Any]]:
        """Every feed with its price and parameters. Free, and cached for an hour."""
        if self._catalogue is None or time.monotonic() - self._catalogue[0] > _CATALOGUE_TTL_SEC:
            response = self._send("/v1/feeds", {}, {})
            if response.status_code != 200:
                raise DataDeskError(f"The catalogue is unavailable (HTTP {response.status_code}). Try again later.")
            self._catalogue = (time.monotonic(), self._json(response)["endpoints"])
        return self._catalogue[1]

    def get(self, path: str, params: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Return the full answer of one feed: ``data`` plus cache age, receipt and metadata."""
        if not _PATH.fullmatch(path):
            raise DataDeskError(f"Not a feed path: {path!r}. Use a path from the catalogue, such as /v1/fx.")
        query = {k: str(v) for k, v in (params or {}).items() if v is not None and v != ""}

        if self._token:
            self._check_listed_price(path)
            response = self._send(path, query, {"Authorization": f"Bearer {self._token}"})
        elif self._key:
            response = self._send(path, query, {})
            if response.status_code == 402:
                self._raise_if_bad_query(response)
                response = self._send(path, query, self._sign(response))
        else:
            response = self._send(path, query, {"X-Trial": "1"})

        if response.status_code == 200:
            return self._json(response)
        self._raise_if_bad_query(response)
        raise self._error(response)

    def changed(self, path: str, since: int) -> dict[str, Any]:
        """Check for free whether a market signal changed since ``since`` (unix seconds). Never pays.

        ``changed`` is True, False, or None when the server does not know. Works only for
        the few feeds that the server supports, without parameters.
        """
        response = self._send("/v1/changed", {"feed": path, "since": str(int(since))}, {})
        if response.status_code == 404:
            raise DataDeskError("The free change check is not available yet. Whether the signal changed is unknown.")
        if response.status_code != 200:
            raise self._error(response)
        return self._json(response)

    def free_check(self, token: str, chain: str = "base") -> dict[str, Any]:
        """Check a token for red flags with the free checker. Never pays, and works without a wallet or token.

        The answer has ``decision``, ``reason`` and ``trade_test``, the result of a simulated buy and sale. New checks
        are limited to a few per hour for each IP address.
        """
        call = {"name": "check_token_or_pool", "arguments": {"token": token, "chain": chain}}
        response = self._send("/mcp", {"src": "a"}, {}, {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": call})
        if response.status_code != 200:
            raise self._error(response)
        body = self._json(response)
        try:
            text = body["result"]["content"][0]["text"]
            answer = None if body["result"].get("isError") else json.loads(text)
        except (KeyError, IndexError, TypeError, AttributeError, ValueError):
            text, answer = "", None
        if not isinstance(answer, dict):
            error = body.get("error")
            message = (error.get("message") if isinstance(error, dict) else None) or text or "no details"
            raise DataDeskError(f"The free check failed: {str(message)[:300]}")
        return answer

    # -- HTTP ------------------------------------------------------------------------------------------------

    def _send(
        self, path: str, query: Mapping[str, str], headers: Mapping[str, str], body: Any = None
    ) -> requests.Response:
        try:
            # No redirects: a token or signed payment must never travel to another host.
            return requests.request(
                "GET" if body is None else "POST",
                self._base_url + path,
                json=body,
                params=query,
                headers={"User-Agent": self._user_agent, "Accept": "application/json", **headers},
                timeout=self._timeout,
                allow_redirects=False,
            )
        except requests.RequestException as exc:
            raise DataDeskError(f"Could not reach the data server ({type(exc).__name__}). Try again later.") from exc

    @staticmethod
    def _json(response: requests.Response) -> dict[str, Any]:
        try:
            body = response.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise DataDeskError(f"The data server sent an unreadable answer (HTTP {response.status_code}).")
        return body

    def _raise_if_bad_query(self, response: requests.Response) -> None:
        """The server reports a wrong parameter inside its 402; paying would not fix it."""
        if response.status_code == 402:
            message = str(self._json(response).get("error", ""))
            if message.startswith("Invalid query"):
                raise DataDeskError(message[:300])

    def _error(self, response: requests.Response) -> DataDeskError:
        if response.status_code == 402:
            message = str(self._json(response).get("error", ""))[:300]
            if self._token or self._key:
                return PaymentRequired(f"The payment was not accepted: {message}")
            return PaymentRequired(
                f"{message}. To continue, set X402_PRIVATE_KEY (a small hot wallet with USDC on Base) or "
                "AGENT_DATA_DESK_TOKEN (prepaid, see /v1/credit)."
            )
        try:
            body = self._json(response)
        except DataDeskError:
            body = {}
        message = str(body.get("error", ""))[:300]
        if response.status_code == 422 and body.get("free_check"):
            return NotSold(message)
        return DataDeskError(f"HTTP {response.status_code}: {message or 'no details'}")

    # -- Payment ---------------------------------------------------------------------------------------------

    def _check_listed_price(self, path: str) -> None:
        for feed in self.catalogue():
            if feed["path"] == path and Decimal(str(feed["price_usd"])) > self.max_price_usd:
                raise BudgetExceeded(f"{path} costs ${feed['price_usd']}, above the ${self.max_price_usd} limit per call.")

    def _sign(self, response: requests.Response) -> dict[str, str]:
        """Sign the payment asked for in ``response`` and return its headers, if it passes every limit."""
        payer = self._get_payer()
        try:
            required = payer.get_payment_required_response(response.headers.get)
        except ValueError as exc:
            raise DataDeskError("The server sent an unreadable payment request. Nothing was signed.") from exc
        accepted = [
            option
            for option in required.accepts
            if option.scheme == "exact"
            and option.network == NETWORK
            and option.asset.lower() == USDC
            and option.pay_to.lower() == PAY_TO
        ]
        if not accepted:
            raise DataDeskError("The server asked for a payment this client does not trust. Nothing was signed.")
        price = Decimal(accepted[0].get_amount()) / 1_000_000
        if price <= 0 or price > self.max_price_usd:
            raise BudgetExceeded(f"This call costs ${price}, above the ${self.max_price_usd} limit per call.")

        with self._lock:
            if self._signed_usd + price > self.budget_usd:
                raise BudgetExceeded(
                    f"This call costs ${price}, but only ${self.budget_usd - self._signed_usd} is left of the "
                    f"${self.budget_usd} budget."
                )
            self._signed_usd += price
        try:
            payload = payer.create_payment_payload(required.model_copy(update={"accepts": accepted[:1]}))
            return payer.encode_payment_signature_header(payload)
        except Exception as exc:
            with self._lock:
                self._signed_usd -= price
            raise DataDeskError(f"Could not sign the payment ({type(exc).__name__}).") from exc

    def _get_payer(self) -> Any:
        if self._payer is None:
            try:
                from eth_account import Account
                from x402 import x402ClientSync
                from x402.http import x402HTTPClientSync
                from x402.mechanisms.evm.exact import ExactEvmScheme
                from x402.mechanisms.evm.signers import EthAccountSigner
            except ImportError as exc:
                raise DataDeskError('Paying from a wallet needs: pip install "agent-data-desk[pay]"') from exc
            try:
                account = Account.from_key(self._key)
            except Exception:
                # The original error can contain the key, so it is not chained.
                raise DataDeskError("X402_PRIVATE_KEY is not a valid private key.") from None
            self._payer = x402HTTPClientSync(x402ClientSync().register(NETWORK, ExactEvmScheme(EthAccountSigner(account))))
        return self._payer
