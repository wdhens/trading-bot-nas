import sys
F=sys.argv[1]; s=open(F).read()
def r(a,b,n=1):
    global s
    assert s.count(a)==n,(s.count(a),a[:90]); s=s.replace(a,b)
r('CHECK_TESTED_CHAINS = ("base", "ethereum", "arbitrum")\n','''CHECK_TESTED_CHAINS = ("base", "ethereum", "arbitrum", "bnb")
# 3.119.0: the weekly accuracy run (tools/chain_accuracy.py) writes pay-server/chain-status.json in our own repository. A chain that fails
# there loses its paid report within hours, and one that passes gets it, without a new release. Unreadable file = the list above.
CHAIN_STATUS_URL = os.getenv("CHAIN_STATUS_URL", "https://raw.githubusercontent.com/wdhens/trading-bot-nas/main/pay-server/chain-status.json")
_CHAIN_STATUS: Dict[str, Any] = {"at": 0.0, "chains": {}, "busy": False}


def _load_chain_status() -> None:
    try:
        rows = _http_get_json(CHAIN_STATUS_URL, timeout=8)["chains"]
        _CHAIN_STATUS["chains"] = {c: bool(v["paid_report"]) for c, v in rows.items() if re.fullmatch(r"[a-z]{2,20}", c) and isinstance(v.get("paid_report"), bool)}
    except Exception as exc:  # noqa: BLE001 - keep what we had
        print("chain status: {}".format(str(exc)[:120]), file=sys.stderr)
    finally:
        _CHAIN_STATUS["busy"] = False


def chain_tested(chain: str) -> bool:
    """Is our check on this chain good enough to sell? Never waits for the network: a refresh runs in the background."""
    if CHAIN_STATUS_URL and time.time() - _CHAIN_STATUS["at"] > 6 * 3600 and not _CHAIN_STATUS["busy"]:
        _CHAIN_STATUS.update(at=time.time(), busy=True)
        threading.Thread(target=_load_chain_status, daemon=True).start()
    return _CHAIN_STATUS["chains"].get(chain, chain in CHECK_TESTED_CHAINS)


''')
r('"accuracy_tested": chain in CHECK_TESTED_CHAINS','"accuracy_tested": chain_tested(chain)')
r('subj != "token" or chain in CHECK_TESTED_CHAINS','subj != "token" or chain_tested(chain)')
r('if (params.get("chain") or "base") not in CHECK_TESTED_CHAINS:','if not chain_tested(params.get("chain") or "base"):')
r('The Telegram bot has the same list (REPORT_CHAINS).','The Telegram bot reads accuracy_tested from the answer.')
# say how to pay, for buyers whose own chain we do not take payments on
r('(also Solana, Sui). Short answer in one call:','(also Solana, BNB Chain, TON, Tron, Sui; pay with USDC on Base, Polygon, Arbitrum, Avalanche or Solana whatever chain the token is on). Short answer in one call:')
r('On Base, Ethereum, Arbitrum and Robinhood Chain it simulates a buy and a sale: honeypot, real taxes, owner powers, owner dump or liquidity pull. Upgrade:','It simulates a buy and a sale: honeypot, real taxes; on EVM chains also owner powers, owner dump or liquidity pull. Upgrade:')
r('(EVM chains, Solana, Sui).','(EVM chains, Solana, TON, Tron, Sui; pay with USDC on any chain we accept, whatever chain the token is on).')
open(F,"w").write(s)
B="telegram-bot/tg_alert_bot.py"; s=open(B).read()
r('REPORT_CHAINS = ("base", "ethereum", "arbitrum")   # only where our check was compared with outside tools; same list as CHECK_TESTED_CHAINS on the server',
  'REPORT_CHAINS = {"base": True, "ethereum": True, "arbitrum": True, "bnb": True}   # where our check was compared with outside tools; every answer of the server updates this (accuracy_tested)')
r('''    return desk("/check?" + urllib.parse.urlencode({"token": token, "chain": "auto", "format": "json", "src": "telegram"}), who)
''','''    code, d = desk("/check?" + urllib.parse.urlencode({"token": token, "chain": "auto", "format": "json", "src": "telegram"}), who)
    if code == 200 and isinstance(d.get("accuracy_tested"), bool) and d.get("chain"):
        REPORT_CHAINS[str(d["chain"])] = d["accuracy_tested"]
    return code, d


def report_open(chain):
    return bool(REPORT_CHAINS.get(str(chain)))
''')
r('d.get("chain") not in REPORT_CHAINS','not report_open(d.get("chain"))')
r('d.get("chain") in REPORT_CHAINS','report_open(d.get("chain"))')
r('parts[1] in REPORT_CHAINS and re.fullmatch(r"[A-Za-z0-9]{8,64}", parts[2])','(report_open(parts[1]) or (parts[1] not in REPORT_CHAINS and token_check(parts[2], "tg-%s" % chat)[0] == 200 and report_open(parts[1]))) and re.fullmatch(r"[A-Za-z0-9_-]{8,64}", parts[2])')
r('we sell it on Base, Ethereum and Arbitrum.','we only sell it on chains where we tested our own results.')
r('''|0x[0-9a-fA-F]{40}|%s)(?![0-9A-Za-z:])" % _B58)''','''|0x[0-9a-fA-F]{40}|[EU]Q[A-Za-z0-9_-]{46}|%s)(?![0-9A-Za-z:_-])" % _B58)''')
open(B,"w").write(s)
