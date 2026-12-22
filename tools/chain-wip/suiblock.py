# ─────────────────────────────────────────────────────────────
# 3.117.0 SALE SIMULATION ON SUI. simulateTransaction on the public GraphQL service runs a transaction on live state without a
# signature. Ours takes SUI or USDC from a public exchange wallet, buys the coin straight from the pool, sends one unit of it to that
# wallet (a blocked or paused coin fails there), sells the rest in the same pool and reports what came back. Nothing is signed,
# sent or spent. Sui coins cannot carry code that runs on a transfer, so a refusal here comes from the coin's deny list or from the pool.
# ─────────────────────────────────────────────────────────────
SUI_COIN = "0x2::sui::SUI"
SUI_SIM_WALLET = os.getenv("SUI_SIM_WALLET", "0x935029ca5219502a47ac9b69f556ccf6e2198b5e7815cf50f68846f723739cbd")     # Binance, public
SUI_SIM_IN = 2 * 10 ** 9                       # 2 SUI, also when the pool is against USDC
SUI_USDC_POOL = "0x51e883ba7c0b566a26cbc8a94cd33eb0abd418a77cc1e60ad22fd9b1f29cd2ab"      # Cetus, USDC first
SUI_CLOCK = "0x6"
SUI_CETUS_CONFIG = "0xdaa46292632c3c4d8f31f23ea0f9b36a28ff3677e9684980e4438403a67a3d8f"
SUI_BLUEFIN_CONFIG = "0x03db251ba509a8d5d8777b6338836082335d93eecbdd09a11e190a1cff51c352"
SUI_SQRT_MIN, SUI_SQRT_MAX = 4295048017, 79226673515401279992447579054       # price limits of both exchanges: accept any price


@functools.lru_cache(maxsize=2)
def _sui_exchange_code(day: int) -> Tuple[Tuple[str, str], ...]:
    d = _sui_gql("{" + " ".join('p{}:package(address:"{}"){{address}}'.format(i, p) for i, (_, p) in enumerate(SUI_POOLS)) + "}", {})
    return tuple((n, d["p{}".format(i)]["address"]) for i, (n, _) in enumerate(SUI_POOLS))


def sui_exchange_code() -> Dict[str, str]:
    """The exchanges upgrade their code and refuse calls to older versions, so the newest address is looked up daily."""
    return dict(_sui_exchange_code(int(time.time() // 86400)))


class SuiTrade:
    """Builds one transaction in the JSON form of Sui's own interface."""

    def __init__(self) -> None:
        self.inputs: List[Dict[str, Any]] = []
        self.commands: List[Dict[str, Any]] = []

    def obj(self, oid: str, mutable: bool = False) -> Dict[str, Any]:
        for i, x in enumerate(self.inputs):
            if x.get("objectId") == oid:
                return {"kind": "INPUT", "input": i}
        self.inputs.append({"objectId": oid, "kind": "SHARED", "mutable": mutable, "mutability": "MUTABLE" if mutable else "IMMUTABLE"})
        return {"kind": "INPUT", "input": len(self.inputs) - 1}

    def pure(self, raw: bytes) -> Dict[str, Any]:
        self.inputs.append({"kind": "PURE", "pure": base64.b64encode(raw).decode()})
        return {"kind": "INPUT", "input": len(self.inputs) - 1}

    def num(self, n: int, size: int = 8) -> Dict[str, Any]:
        return self.pure(int(n).to_bytes(size, "little"))

    def add(self, command: Dict[str, Any]) -> int:
        self.commands.append(command)
        return len(self.commands) - 1

    def call(self, target: str, types: List[str], args: List[Dict[str, Any]]) -> int:
        pkg, mod, fn = target.split("::")
        return self.add({"moveCall": {"package": pkg, "module": mod, "function": fn, "typeArguments": types, "arguments": args}})

    @staticmethod
    def out(cmd: int, sub: int = 0) -> Dict[str, Any]:
        return {"kind": "RESULT", "result": cmd, "subresult": sub}


def sui_swap(t: SuiTrade, pkgs: Dict[str, str], dex: str, pool: str, a: str, b: str, a_to_b: bool, paying: Dict[str, Any], amount: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Adds a swap that spends the whole balance `paying`. Returns (what was bought, what is left of the payment)."""
    zero = t.out(t.call("0x2::balance::zero", [b if a_to_b else a], []))
    side = [paying, zero] if a_to_b else [zero, paying]
    way, exact = t.pure(bytes([a_to_b])), t.pure(b"\1")
    limit = t.num(SUI_SQRT_MIN if a_to_b else SUI_SQRT_MAX, 16)
    if dex == "Cetus":
        r = t.call(pkgs[dex] + "::pool::flash_swap", [a, b], [t.obj(SUI_CETUS_CONFIG), t.obj(pool, True), way, exact, amount, limit, t.obj(SUI_CLOCK)])
        t.call(pkgs[dex] + "::pool::repay_flash_swap", [a, b], [t.obj(SUI_CETUS_CONFIG), t.obj(pool, True)] + side + [t.out(r, 2)])
        got, rest = (t.out(r, 1), t.out(r, 0)) if a_to_b else (t.out(r, 0), t.out(r, 1))
        return got, rest
    r = t.call(pkgs[dex] + "::pool::swap", [a, b], [t.obj(SUI_CLOCK), t.obj(SUI_BLUEFIN_CONFIG), t.obj(pool, True)] + side +
               [way, exact, amount, t.num(0), limit])
    return (t.out(r, 1), t.out(r, 0)) if a_to_b else (t.out(r, 0), t.out(r, 1))


def sui_sim_result(out: Dict[str, Any], spent: int, sim: Dict[str, Any], bought: int, worth: int, sell_from: int) -> Dict[str, Any]:
    """Pure: reads the answer of simulateTransaction."""
    eff = sim.get("effects") or {}
    if eff.get("status") == "SUCCESS":
        def number(cmd: int) -> int:
            return int.from_bytes(base64.b64decode(sim["outputs"][cmd]["returnValues"][0]["value"]["bcs"]), "little")
        if not number(bought):
            out["why"] = "the purchase could not be simulated"
            return out
        out.update({"tested": True, "buy_ok": True, "sell_ok": number(worth) > 0, "buy_tax_pct": 0.0, "sell_tax_pct": 0.0,   # a Sui coin cannot tax a transfer
                    "round_trip_loss_pct": round(100 * (1 - number(worth) / number(spent)), 2)})
        if not out["sell_ok"]:
            out["sell_error"] = "the sale paid nothing"
        return out
    msg = str((eff.get("executionError") or {}).get("message") or "")
    if re.search("deny list|denied|global pause|is paused for", msg, re.I):
        out.update({"tested": True, "buy_ok": False, "sell_ok": None, "buy_error": "the issuer blocks transfers of this coin right now"})
        return out
    at = re.search(r"(\d+)(?:st|nd|rd|th) command", msg)
    out["why"] = "the {} could not be simulated".format("sale" if at and int(at.group(1)) > sell_from else "purchase")
    out["error"] = msg
    return out


def sui_trade_sim(coin: str, pool: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Same shape as build_trade_sim(). Failures that are ours, not the coin's, end as tested=False."""
    out: Dict[str, Any] = {"tested": False, "size": "2 SUI", "method": "simulateTransaction on live chain state; nothing was signed or spent"}
    if not pool:
        out["why"] = "no pool on the exchanges we simulate"
        return out
    if pool["depth_usd"] < 2 * SIM_MIN_POOL_USD:
        out["why"] = "the deepest pool holds under ${:,.0f}".format(SIM_MIN_POOL_USD)
        return out
    quote = SUI_COIN if pool["quote"] == "SUI" else SUI_USDC
    size, coin_is_a = SUI_SIM_IN, pool["coin_side"] == "a"
    out.update({"venue": pool["venue"], "pool": pool["pool"], "quote": pool["quote"], "pool_quote_usd": pool["depth_usd"] / 2})
    a, b = (coin, quote) if coin_is_a else (quote, coin)
    t = SuiTrade()
    pkgs = sui_exchange_code()
    paid = t.out(t.add({"splitCoins": {"coin": {"kind": "GAS"}, "amounts": [t.num(size)]}}))
    paid, amount, spare = t.out(t.call("0x2::coin::into_balance", [SUI_COIN], [paid])), t.num(size), []
    if quote != SUI_COIN:                                # the wallet buys its USDC first, inside the same simulation
        paid, dust = sui_swap(t, pkgs, "Cetus", SUI_USDC_POOL, SUI_USDC, SUI_COIN, False, paid, amount)
        amount, spare = t.out(t.call("0x2::balance::value", [quote], [paid])), [(SUI_COIN, dust)]
    spent = t.call("0x2::balance::value", [quote], [paid])
    got, rest = sui_swap(t, pkgs, pool["venue"], pool["pool"], a, b, not coin_is_a, paid, amount)
    bought = t.call("0x2::balance::value", [coin], [got])
    one = t.out(t.call("0x2::balance::split", [coin], [got, t.num(1)]))
    keep = [t.out(t.call("0x2::coin::from_balance", [coin], [one]))]
    left = t.out(t.call("0x2::balance::value", [coin], [got]))
    sell_from = len(t.commands)
    back, dust = sui_swap(t, pkgs, pool["venue"], pool["pool"], a, b, coin_is_a, got, left)
    worth = t.call("0x2::balance::value", [quote], [back])
    keep += [t.out(t.call("0x2::coin::from_balance", [ty], [x])) for ty, x in [(quote, back), (quote, rest), (coin, dust)] + spare]
    t.add({"transferObjects": {"objects": keep, "address": t.pure(bytes.fromhex(SUI_SIM_WALLET[2:]))}})
    tx = {"sender": SUI_SIM_WALLET, "kind": {"kind": "PROGRAMMABLE_TRANSACTION", "programmableTransaction": {"inputs": t.inputs, "commands": t.commands}}}
    sim = _sui_gql("query($t:JSON!){simulateTransaction(transaction:$t,checksEnabled:true,doGasSelection:true){effects{status executionError{message function{name module{name}}}} "
                   "outputs{returnValues{value{bcs}}}}}", {"t": tx})["simulateTransaction"]
    return sui_sim_result(out, spent, sim, bought, worth, sell_from)
