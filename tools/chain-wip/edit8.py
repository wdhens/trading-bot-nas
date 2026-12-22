import sys
F=sys.argv[1]; s=open(F).read()
def r(a,b,n=1):
    global s
    assert s.count(a)==n,(s.count(a),a[:90]); s=s.replace(a,b)
r('A simulated buy and sale (honeypot test, real taxes); on EVM chains also with the owner powers used against the buyer. Not advice. $0.02.','Simulates a buy and a sale (honeypot test, real taxes), on EVM chains also owner powers. Not advice. $0.02.')
r('''def checker_home_page(recent: List[Dict[str, Any]], msg: str = "") -> str:''','''OWN_CHAIN_COINS = {"btc": "Bitcoin", "bitcoin": "Bitcoin", "eth": "Ethereum", "ethereum": "Ethereum", "sol": "Solana", "solana": "Solana", "bnb": "BNB",
                   "xrp": "XRP", "ripple": "XRP", "ada": "Cardano", "cardano": "Cardano", "doge": "Dogecoin", "dogecoin": "Dogecoin", "ltc": "Litecoin",
                   "litecoin": "Litecoin", "ton": "Toncoin", "toncoin": "Toncoin", "trx": "TRON", "tron": "TRON", "sui": "Sui", "avax": "Avalanche",
                   "dot": "Polkadot", "xlm": "Stellar", "xmr": "Monero", "monero": "Monero", "bch": "Bitcoin Cash", "hbar": "Hedera", "atom": "Cosmos"}


def checker_name_help(text: str) -> Optional[str]:
    """3.119.0: people new to this type a coin's name. None when the text is not a short name. The text itself is never shown back."""
    name = re.sub(r"\\s+", " ", text).strip().lstrip("$").lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9 ._+-]{1,29}", name) or re.match(r"0x[0-9a-f]{8}", name) or len(name.split()) > 4:
        return None
    if name in OWN_CHAIN_COINS:
        return ("{0} is the coin of its own network, so it has no contract address and this check does not apply. If somebody offers you a token "
                "called {0} with a contract address, it is a different token: paste that address.".format(OWN_CHAIN_COINS[name]))
    with _CHECKER_LOCK:
        _checker_load()
        hits = sorted((v for v in _CHECKER_STATE["results"].values() if v.get("subject") == "token" and str(v.get("symbol") or "").lower() == name
                       and checker_indexable(v)), key=lambda v: -v["ts"])[:5]
    found = "; ".join("{} on {} ({})".format(v["query"]["token"], v["query"].get("chain") or "base", CHECKER_LABEL[v["decision"]][0].lower()) for v in hits)
    return ("A name is not enough: anyone can give a token any name. We need its contract address, the long code that starts with 0x, T, EQ or other letters. "
            "Copy it from the project's own website or from the page of the token in your wallet app. "
            + ("Tokens with this name that were checked here before: {}. Yours can be another one, so compare the address. ".format(found) if found else "")
            + "If the seller cannot give you a contract address, there is nothing on a public chain to check. Treat that as a warning sign.")


def checker_home_page(recent: List[Dict[str, Any]], msg: str = "") -> str:''')
r('''            if not params:
                return 400, json.dumps({"error": err}).encode(), js,''','''            if not params:
                err = (checker_name_help((query.get("token") or [""])[0]) if "token" in query else None) or err
                return 400, json.dumps({"error": err}).encode(), js,''')
r('''            params, err = validate_verdict(checker_auto(query))
            if not params:
                return 400, checker_home_page(''','''            params, err = validate_verdict(checker_auto(query))
            if not params:
                err = (checker_name_help((query.get("token") or [""])[0]) if "token" in query else None) or err
                return 400, checker_home_page(''')
r('A buy and a sale are simulated for tokens on Base, Ethereum, Arbitrum and Robinhood Chain "\n                    "that Aave does not list; elsewhere trading reads not_tested. On Solana, Sui and Tron a small purchase and sale are simulated too, when the main pool is on an exchange we cover.','A buy and a sale are simulated for tokens on Base, Ethereum, Arbitrum, BNB Chain, Robinhood Chain, Solana, Tron and Sui, "\n                    "and a sale by a real holder on TON, when the token has a pool on an exchange we cover; otherwise trading reads not_tested.')
r('give exactly one of token (0x address) or pool','give exactly one of token (contract address) or pool')
open(F,"w").write(s)
