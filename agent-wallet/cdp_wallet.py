"""CLI for the restricted agent wallet (CDP server wallet, USDC on Base).
Env (never in the repo): CDP_API_KEY_ID, CDP_API_KEY_SECRET, CDP_WALLET_SECRET.
  python3 cdp_wallet.py address
  python3 cdp_wallet.py balance
  python3 cdp_wallet.py pay <0xTo> <usd> <purpose>   # only through wallet_guard
Requires: pip install cdp-sdk. All spends pass wallet_guard.check_spend first.
"""
import asyncio, sys
import wallet_guard as g

NAME = "agent-budget"
NETWORK = "base"


async def _acct(cdp):
    return await cdp.evm.get_or_create_account(name=NAME)


async def _balance(acct):
    res = await acct.list_token_balances(network=NETWORK)
    for b in res.balances:
        if (b.token.symbol or "").upper() == "USDC":
            return b.amount.amount / (10 ** b.amount.decimals)
    return 0.0


async def main(argv):
    from cdp import CdpClient, parse_units
    async with CdpClient() as cdp:
        acct = await _acct(cdp)
        cmd = argv[0]
        if cmd == "address":
            print(acct.address)
        elif cmd == "balance":
            print("%.6f" % await _balance(acct))
        elif cmd == "pay":
            to, usd, purpose = argv[1], float(argv[2]), argv[3]
            ok, why = g.check_spend(to, usd, await _balance(acct))
            if not ok:
                print("REFUSED:", why)
                return 2
            tx = await acct.transfer(to=to, amount=parse_units(str(usd), 6), token="usdc", network=NETWORK)
            g.record_spend(to, usd, purpose, str(tx))
            print("sent", tx)
        else:
            print(__doc__)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
