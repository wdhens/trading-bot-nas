"""Guarded x402 test buys from the agent wallet (CDP server wallet signs, USDC on Base).

  python3 x402_buy.py <url> <purpose>        # GET a paid x402 URL
Every payment is filtered by wallet_guard (allowlisted payTo, caps, never overdraw, pause on anomaly)
BEFORE signing, and recorded in spend_log.jsonl AFTER. Env: CDP_API_KEY_ID/SECRET, CDP_WALLET_SECRET.
Requires: pip install cdp-sdk "x402[evm,requests]"
Importable: buy(url, purpose) -> dict(status, body, paid_usd, reason)
"""
import asyncio, sys, threading
import wallet_guard as g

USDC_DECIMALS = 6


class _Loop:
    """Background event loop so the sync x402 client can call the async CDP SDK."""
    def __init__(self):
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()

    def run(self, coro, timeout=60):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)


class CdpSigner:
    """x402 ClientEvmSigner backed by the CDP server account."""
    def __init__(self, loop, acct):
        self._loop, self._acct = loop, acct
        self.address = acct.address

    def sign_typed_data(self, domain, types, primary_type, message):
        from cdp.evm_transaction_types import EIP712Domain
        d = {k: getattr(domain, k, None) for k in ("name", "version", "chain_id", "verifying_contract", "salt")}
        t = {n: [{"name": f.name, "type": f.type} if hasattr(f, "name") else f for f in fs] for n, fs in types.items()}
        dom = EIP712Domain(**{k: v for k, v in d.items() if v is not None})
        sig = self._loop.run(self._acct.sign_typed_data(dom, t, primary_type, message))
        return bytes.fromhex(sig[2:] if sig.startswith("0x") else sig)


def buy(url, purpose):
    from cdp import CdpClient
    from x402 import x402ClientSync
    from x402.mechanisms.evm.exact import register_exact_evm_client
    from x402.http.clients import x402_requests

    lp = _Loop()
    cdp = CdpClient()
    acct = lp.run(cdp.evm.get_or_create_account(name="agent-budget"))
    res = lp.run(acct.list_token_balances(network="base"))
    bal = 0.0
    for b in res.balances:
        if (b.token.symbol or "").upper() == "USDC":
            bal = b.amount.amount / 10 ** b.amount.decimals
    state = {"paid": 0.0, "why": ""}

    def guard_policy(version, reqs):
        ok_reqs = []
        for r in reqs:
            usd = int(r.get_amount()) / 10 ** USDC_DECIMALS
            ok, why = g.check_spend(r.pay_to, usd, bal)
            if ok:
                ok_reqs.append(r)
            else:
                state["why"] = "%s (to %s, $%.4f)" % (why, r.pay_to, usd)
        return ok_reqs

    def after(ctx):
        r = ctx.selected_requirements
        usd = int(r.get_amount()) / 10 ** USDC_DECIMALS
        g.record_spend(r.pay_to, usd, purpose, "x402:" + url)
        state["paid"] += usd

    client = x402ClientSync()
    register_exact_evm_client(client, CdpSigner(lp, acct), networks="eip155:8453", policies=[guard_policy])
    client.on_after_payment_creation(after)
    try:
        resp = x402_requests(client).get(url, timeout=60)
        return {"status": resp.status_code, "body": resp.text[:2000], "paid_usd": state["paid"], "reason": state["why"]}
    except Exception as e:  # refused by guard or failed
        return {"status": None, "body": "", "paid_usd": state["paid"], "reason": state["why"] or repr(e)[:300]}


if __name__ == "__main__":
    out = buy(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "test buy")
    print(out)
    sys.exit(0 if out["status"] == 200 else 2)
