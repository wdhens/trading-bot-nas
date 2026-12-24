import base64
import json

import pytest
import requests

from agent_data_desk import BudgetExceeded, DataDeskClient, DataDeskError, PaymentRequired, get_functions
from agent_data_desk.client import NETWORK, PAY_TO, USDC

KEY = "0x" + "11" * 32  # throwaway test key, never funded


def reply(status, body):
    r = requests.Response()
    r.status_code = status
    r._content = json.dumps(body).encode()
    return r


def quote(amount="20000", error="PAYMENT-SIGNATURE header is required", **changes):
    option = {"scheme": "exact", "network": NETWORK, "amount": amount, "asset": USDC, "payTo": PAY_TO,
              "maxTimeoutSeconds": 60, "extra": {"name": "USD Coin", "version": "2"}, **changes}
    body = {"x402Version": 2, "error": error, "accepts": [option],
            "resource": {"url": "https://example.test/v1/regime", "description": "", "mimeType": "application/json"}}
    response = reply(402, body)
    response.headers["PAYMENT-REQUIRED"] = base64.b64encode(json.dumps(body).encode()).decode()
    return response


OK = {"timestamp": 1797900000, "data": {"label": "neutral"}, "cache": {"age_sec": 5}}
CATALOGUE = {"endpoints": [
    {"path": "/v1/regime", "title": "Regime", "price_usd": 0.02, "description": "Crypto regime"},
    {"path": "/v1/lending-rates", "title": "Lending", "price_usd": 0.01, "description": "Lending rates",
     "optional_query_parameters": {"asset": "USDC"}},
    {"path": "/v1/pass", "title": "Pass", "price_usd": 5.0, "description": "30-day pass"}]}


@pytest.fixture
def server(monkeypatch):
    """Records requests and plays back queued replies."""
    monkeypatch.delenv("X402_PRIVATE_KEY", raising=False)
    monkeypatch.delenv("AGENT_DATA_DESK_TOKEN", raising=False)

    class Server:
        calls, replies = [], []

        def request(self, method, url, **kwargs):
            self.calls.append({"method": method, "url": url, **kwargs})
            if url.endswith("/v1/feeds"):
                return reply(200, CATALOGUE)
            return self.replies.pop(0)

    fake = Server()
    fake.calls, fake.replies = [], []
    monkeypatch.setattr(requests, "request", fake.request)
    return fake


def signed(call):
    return any("payment" in name.lower() for name in call["headers"])


def test_without_wallet_uses_the_free_trial(server):
    server.replies = [reply(200, OK)]
    assert DataDeskClient().get("/v1/regime", {"coin": "ETH", "x": None})["data"] == {"label": "neutral"}
    call = server.calls[0]
    assert call["headers"]["X-Trial"] == "1" and call["params"] == {"coin": "ETH"} and not call["allow_redirects"]


def test_used_up_trial_says_how_to_pay(server):
    server.replies = [quote(error="Free trial used up")]
    with pytest.raises(PaymentRequired, match="X402_PRIVATE_KEY"):
        DataDeskClient().get("/v1/regime")


def test_wallet_pays_and_counts_spend(server):
    server.replies = [quote(), reply(200, OK)]
    desk = DataDeskClient(KEY)
    desk.get("/v1/regime")
    assert not signed(server.calls[0]) and signed(server.calls[1])
    assert desk.signed_usd == 0.02


def test_price_and_budget_limits_stop_signing(server):
    server.replies = [quote("60000")]
    with pytest.raises(BudgetExceeded):
        DataDeskClient(KEY).get("/v1/regime")
    server.replies = [quote(), reply(200, OK), quote()]
    desk = DataDeskClient(KEY, budget_usd=0.03)
    desk.get("/v1/regime")
    with pytest.raises(BudgetExceeded):
        desk.get("/v1/regime")
    assert desk.signed_usd == 0.02
    assert sum(map(signed, server.calls)) == 1


@pytest.mark.parametrize("change", [
    {"payTo": "0x" + "22" * 20}, {"asset": "0x" + "33" * 20}, {"network": "eip155:1"}, {"scheme": "upto"}])
def test_never_signs_an_unexpected_payment(server, change):
    server.replies = [quote(**change)]
    desk = DataDeskClient(KEY)
    with pytest.raises(DataDeskError):
        desk.get("/v1/regime")
    assert len(server.calls) == 1 and desk.signed_usd == 0


def test_unreadable_payment_request_is_not_signed(server):
    server.replies = [reply(402, {"error": "?"})]
    with pytest.raises(DataDeskError, match="Nothing was signed"):
        DataDeskClient(KEY).get("/v1/regime")


def test_bad_query_is_not_paid(server):
    server.replies = [quote(error="Invalid query: Missing parameter 'pool'")]
    with pytest.raises(DataDeskError, match="Missing parameter"):
        DataDeskClient(KEY).get("/v1/pool-check")
    assert len(server.calls) == 1


def test_bad_key_is_not_leaked(server):
    server.replies = [quote()]
    with pytest.raises(DataDeskError) as error:
        DataDeskClient("0xsecret").get("/v1/regime")
    assert "secret" not in str(error.value) and error.value.__cause__ is None


def test_token_is_sent_and_expensive_feeds_are_refused(server):
    server.replies = [reply(200, OK)]
    desk = DataDeskClient(token="adt_test")
    desk.get("/v1/regime")
    assert server.calls[-1]["headers"]["Authorization"] == "Bearer adt_test"
    with pytest.raises(BudgetExceeded):
        desk.get("/v1/pass")


@pytest.mark.parametrize("path", ["https://evil.test/v1/x", "/v1/../admin", "/v1/x?y=1", "/v1/x\n", "/requests"])
def test_only_feed_paths(server, path):
    with pytest.raises(DataDeskError):
        DataDeskClient().get(path)
    assert not server.calls


NOT_SOLD = {"error": "Not for sale on base", "charged": False, "free_check": "https://example.test/check"}


def mcp(answer, **changes):
    return reply(200, {"jsonrpc": "2.0", "id": 1, "result": {"content": [{"type": "text", "text": json.dumps(answer)}], **changes}})


def test_token_check_uses_the_free_checker_where_nothing_is_sold(server):
    server.replies = [reply(422, NOT_SOLD), mcp({"decision": "CAUTION"})]
    desk = DataDeskClient(KEY)
    tools = {f.__name__: f for f in get_functions(desk)}
    assert json.loads(tools["token_check"]("0xabc")) == {"data": {"decision": "CAUTION"}}
    call = server.calls[1]
    assert call["method"] == "POST" and call["url"].endswith("/mcp") and not call["allow_redirects"]
    assert call["json"]["params"]["arguments"] == {"token": "0xabc", "chain": "base"}
    assert desk.signed_usd == 0 and not any(map(signed, server.calls))


def test_free_check_never_sends_the_prepaid_token(server):
    server.replies = [mcp({"decision": "CAUTION"})]
    DataDeskClient(token="adt_test").free_check("0xabc")
    assert "Authorization" not in server.calls[0]["headers"]


@pytest.mark.parametrize("answer", [
    reply(429, {"error": "Too many checks"}), reply(200, {"error": {"message": "bad token"}}), reply(200, {"result": None}),
    mcp({"decision": "CAUTION"}, isError=True), mcp("text")])
def test_failed_free_check_raises(server, answer):
    server.replies = [answer]
    with pytest.raises(DataDeskError):
        DataDeskClient().free_check("0xabc")


def test_functions_return_json_and_never_raise(server):
    tools = {f.__name__: f for f in get_functions(DataDeskClient())}
    server.replies = [reply(200, OK), reply(502, {"error": "Upstream feed error"})]
    assert json.loads(tools["crypto_market_regime"]("ETH")) == {
        "data": {"label": "neutral"}, "answered_at": 1797900000, "cache_age_sec": 5}
    assert "Upstream" in json.loads(tools["crypto_event_risk"]())["error"]
    assert "JSON object" in json.loads(tools["call_data_feed"]("/v1/regime", "[1]"))["error"]


@pytest.mark.parametrize("credentials", [{}, {"private_key": KEY}, {"token": "adt_test"}])
def test_change_check_is_always_free(server, credentials):
    server.replies = [reply(200, {"changed": None}), reply(404, {"error": "Not found"}), quote()]
    check = {f.__name__: f for f in get_functions(DataDeskClient(**credentials))}["market_signal_changed"]
    assert json.loads(check("regime", 1797900000)) == {"changed": None}
    assert "unknown" in json.loads(check("regime", 1797900000))["error"]
    assert "error" in json.loads(check("regime", 1797900000))
    assert server.calls[0]["params"] == {"feed": "/v1/regime", "since": "1797900000"}
    for call in server.calls:
        assert not signed(call) and not {"X-Trial", "Authorization"} & set(call["headers"])


def test_generic_call_accepts_any_parameter_name(server):
    server.replies = [reply(200, OK)]
    tools = {f.__name__: f for f in get_functions(DataDeskClient())}
    tools["call_data_feed"]("/v1/regime", '{"path": "a", "asset": "USDC"}')
    assert server.calls[0]["params"] == {"path": "a", "asset": "USDC"}


def test_feed_list_is_searchable_and_hides_what_cannot_be_bought(server):
    tools = {f.__name__: f for f in get_functions(DataDeskClient())}
    assert [f["path"] for f in json.loads(tools["list_data_feeds"]())["feeds"]] == ["/v1/regime", "/v1/lending-rates"]
    found = json.loads(tools["list_data_feeds"]("lending rates"))["feeds"]
    assert found[0]["optional_params"] == {"asset": "USDC"}
