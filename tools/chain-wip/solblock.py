# ─────────────────────────────────────────────────────────────
# 3.117.0 SALE SIMULATION ON SOLANA. simulateTransaction runs a purchase and then the sale of everything that was bought, in
# one transaction on live state. Free nodes allow it without a signature (sigVerify=false), so the trade is run from the
# public address of a large exchange that holds SOL and USDC: nothing is signed, sent or spent. We build the swap
# ourselves; account lists come from the programs' own on-chain interface files and from real trades, read on 2026-12-22.
# Covered: pump.fun curve, PumpSwap, Raydium CPMM and CLMM, Orca. A pool we cannot build a trade for is "not tested", never a
# finding. Tokens that run their own code on a transfer need extra accounts and are not simulated.
# ─────────────────────────────────────────────────────────────
SOL_SYSTEM, SOL_ATA = "11111111111111111111111111111111", "ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL"
SOL_TOKEN, SOL_TOKEN22 = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA", "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
SOL_MEMO, SOL_PUMP_FEES = "MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr", "pfeeUxB6jkeY1Hxd7CsFCAjcbHA9rWtchMGdZ6VojVZ"
SOL_USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
SOL_SIM_WALLET = os.getenv("SOL_SIM_WALLET", "9WzDXwBbmkg8ZTbNMqUxvQRAyrZzDsGYdLVL9zYtAWWM")     # Binance, public
SOL_SIM_IN = {SOL_WRAPPED: 2 * 10 ** 8, SOL_USDC: 15 * 10 ** 6}           # 0.2 SOL or 15 USDC
SOL_SIM_GONE = ("InsufficientFundsForRent", "BlockhashNotFound", "ProgramAccountNotFound", "AccountNotFound")   # our side, not the token's


def _u64(n: int) -> bytes:
    return int(n).to_bytes(8, "little")


def _key(d: bytes, at: int) -> str:
    return b58encode(d[at:at + 32])


def sol_ata(owner: str, mint: str, program: str) -> str:
    return sol_pda([b58decode(owner), b58decode(program), b58decode(mint)], SOL_ATA)


def _compact(n: int) -> bytes:
    out = b""
    while n > 127:
        out, n = out + bytes([n & 127 | 128]), n >> 7
    return out + bytes([n])


def sol_transaction(payer: str, ixs: List[Tuple[str, List[Tuple[str, int, int]], bytes]]) -> bytes:
    """Unsigned legacy transaction. ixs: (program, [(account, signer, writable)], data)."""
    meta: Dict[str, List[int]] = {payer: [1, 1]}
    for prog, accs, _ in ixs:
        for k, s, w in accs:
            e = meta.setdefault(k, [0, 0])
            e[0], e[1] = e[0] | s, e[1] | w
        meta.setdefault(prog, [0, 0])
    keys = sorted(meta, key=lambda k: (k != payer, -meta[k][0], -meta[k][1]))
    pos = {k: i for i, k in enumerate(keys)}
    signers = [k for k in keys if meta[k][0]]
    msg = bytes([len(signers), sum(not meta[k][1] for k in signers), sum(meta[k] == [0, 0] for k in keys)]) + _compact(len(keys))
    msg += b"".join(b58decode(k) for k in keys) + bytes(32) + _compact(len(ixs))
    for prog, accs, data in ixs:
        msg += bytes([pos[prog]]) + _compact(len(accs)) + bytes(pos[k] for k, _, _ in accs) + _compact(len(data)) + data
    return _compact(len(signers)) + bytes(64 * len(signers)) + msg


class SolanaSim:
    """One buy-and-sell run for one token in one pool."""

    def __init__(self, mint: str, pool: Dict[str, Any], program: str):
        self.mint, self.venue, self.pool, self.prog = mint, pool["venue"], pool["pool"], program
        self.quote = SOL_WRAPPED if pool["quote"] == "SOL" else SOL_USDC
        self.me, self.amount = SOL_SIM_WALLET, SOL_SIM_IN[self.quote]
        self.my_token, self.my_quote = sol_ata(self.me, mint, program), sol_ata(self.me, self.quote, SOL_TOKEN)
        extra = [k for k in (sol_pda([b"global_config"], SOL_PUMPSWAP) if self.venue == "PumpSwap" else
                             sol_pda([b"global"], SOL_PUMP) if self.venue.startswith("pump.fun") else None,) if k]
        accs = _sol_accounts([self.pool] + extra)
        if not all(accs):
            raise RuntimeError("pool account could not be read")
        self.data, self.config = (base64.b64decode(accs[0]["data"][0]), base64.b64decode(accs[-1]["data"][0]))

    def swap(self, buy: bool, amount: int) -> Tuple[str, List[Tuple[str, int, int]], bytes]:
        v = self.venue
        return (self._pumpswap if v == "PumpSwap" else self._curve if v.startswith("pump.fun") else self._orca if v == "Orca"
                else self._cpmm if v == "Raydium CPMM" else self._clmm)(buy, amount)

    def _pumpswap(self, buy: bool, amount: int) -> Tuple[str, List[Tuple[str, int, int]], bytes]:
        d, g, me, q = self.data, self.config, self.me, self.quote
        if _key(d, 43) != self.mint or _key(d, 75) != q:
            raise RuntimeError("the pool has the token on the other side")
        fee_to = _key(g, 57) if not d[243] else _key(g, 385)              # reserved_fee_recipient for "mayhem mode" coins
        creator = sol_pda([b"creator_vault", d[211:243]], SOL_PUMPSWAP)
        volume = sol_pda([b"user_volume_accumulator", b58decode(me)], SOL_PUMPSWAP)
        burn, vol_q = _key(g, 643), sol_ata(volume, q, SOL_TOKEN)         # first of the eight buyback recipients
        a = [(self.pool, 0, 1), (me, 1, 1), (sol_pda([b"global_config"], SOL_PUMPSWAP), 0, 0), (self.mint, 0, 0), (q, 0, 0), (self.my_token, 0, 1),
             (self.my_quote, 0, 1), (_key(d, 139), 0, 1), (_key(d, 171), 0, 1), (fee_to, 0, 0), (sol_ata(fee_to, q, SOL_TOKEN), 0, 1),
             (self.prog, 0, 0), (SOL_TOKEN, 0, 0), (SOL_SYSTEM, 0, 0), (SOL_ATA, 0, 0), (sol_pda([b"__event_authority"], SOL_PUMPSWAP), 0, 0),
             (SOL_PUMPSWAP, 0, 0), (sol_ata(creator, q, SOL_TOKEN), 0, 1), (creator, 0, 0)]
        if buy:
            a += [(sol_pda([b"global_volume_accumulator"], SOL_PUMPSWAP), 0, 0), (volume, 0, 1)]
        a += [(sol_pda([b"fee_config", b58decode(SOL_PUMPSWAP)], SOL_PUMP_FEES), 0, 0), (SOL_PUMP_FEES, 0, 0)]
        if len(d) > 244 and d[244]:                                       # cashback coin
            a += [(vol_q, 0, 1)] + ([] if buy else [(volume, 0, 1)])
        a += [(sol_pda([b"pool-v2", b58decode(self.mint)], SOL_PUMPSWAP), 0, 0), (burn, 0, 0), (sol_ata(burn, q, SOL_TOKEN), 0, 1)]
        return (SOL_PUMPSWAP, a, bytes.fromhex("c62e1552b4d9e870") + _u64(amount) + _u64(1) + b"\0" if buy else
                bytes.fromhex("33e685a4017f83ad") + _u64(amount) + _u64(0))

    def _curve(self, buy: bool, amount: int) -> Tuple[str, List[Tuple[str, int, int]], bytes]:
        d, g, me, q = self.data, self.config, self.me, SOL_WRAPPED
        fee_to = _key(g, 41) if not d[81] else _key(g, 483)
        burn = _key(g, 741)
        creator = sol_pda([b"creator-vault", d[49:81]], SOL_PUMP)
        volume = sol_pda([b"user_volume_accumulator", b58decode(me)], SOL_PUMP)
        a = [(sol_pda([b"global"], SOL_PUMP), 0, 0), (self.mint, 0, 0), (q, 0, 0), (self.prog, 0, 0), (SOL_TOKEN, 0, 0), (SOL_ATA, 0, 0),
             (fee_to, 0, 1), (sol_ata(fee_to, q, SOL_TOKEN), 0, 1), (burn, 0, 1), (sol_ata(burn, q, SOL_TOKEN), 0, 1), (self.pool, 0, 1),
             (sol_ata(self.pool, self.mint, self.prog), 0, 1), (sol_ata(self.pool, q, SOL_TOKEN), 0, 1), (me, 1, 1), (self.my_token, 0, 1),
             (self.my_quote, 0, 1), (creator, 0, 1), (sol_ata(creator, q, SOL_TOKEN), 0, 1),
             (sol_pda([b"sharing-config", b58decode(self.mint)], SOL_PUMP_FEES), 0, 0)]
        if buy:
            a.append((sol_pda([b"global_volume_accumulator"], SOL_PUMP), 0, 0))
        a += [(volume, 0, 1), (sol_ata(volume, q, SOL_TOKEN), 0, 1), (sol_pda([b"fee_config", b58decode(SOL_PUMP)], SOL_PUMP_FEES), 0, 0),
              (SOL_PUMP_FEES, 0, 0), (SOL_SYSTEM, 0, 0), (sol_pda([b"__event_authority"], SOL_PUMP), 0, 0), (SOL_PUMP, 0, 0)]
        return (SOL_PUMP, a, bytes.fromhex("c2ab1c46684d5b2f") + _u64(amount) + _u64(1) if buy else bytes.fromhex("5df6823ce7e940b2") + _u64(amount) + _u64(0))

    def _sides(self, buy: bool) -> Tuple[Tuple[str, str, str], Tuple[str, str, str]]:
        """((my account, mint, program) paid in, the same for paid out)."""
        t, q = (self.my_token, self.mint, self.prog), (self.my_quote, self.quote, SOL_TOKEN)
        return (q, t) if buy else (t, q)

    def _cpmm(self, buy: bool, amount: int) -> Tuple[str, List[Tuple[str, int, int]], bytes]:
        d, (i, o) = self.data, self._sides(buy)
        vault = {_key(d, 168): _key(d, 72), _key(d, 200): _key(d, 104)}
        a = [(self.me, 1, 1), (sol_pda([b"vault_and_lp_mint_auth_seed"], SOL_CPMM), 0, 0), (_key(d, 8), 0, 0), (self.pool, 0, 1), (i[0], 0, 1), (o[0], 0, 1),
             (vault[i[1]], 0, 1), (vault[o[1]], 0, 1), (i[2], 0, 0), (o[2], 0, 0), (i[1], 0, 0), (o[1], 0, 0), (_key(d, 296), 0, 1)]
        return SOL_CPMM, a, bytes.fromhex("8fbe5adac41e33de") + _u64(amount) + _u64(0)

    def _ticks(self, tick: int, span: int, down: bool) -> List[int]:
        first = tick // span * span
        return [first + k * (-span if down else span) for k in range(3)]

    def _clmm(self, buy: bool, amount: int) -> Tuple[str, List[Tuple[str, int, int]], bytes]:
        d, (i, o) = self.data, self._sides(buy)
        vault = {_key(d, 73): _key(d, 137), _key(d, 105): _key(d, 169)}
        tick, span = int.from_bytes(d[269:273], "little", signed=True), 60 * int.from_bytes(d[235:237], "little")
        pk, down, bits = b58decode(self.pool), i[1] == _key(d, 73), int.from_bytes(d[904:1032], "little")
        # the pool keeps a bitmap of the price ranges that hold liquidity: pass the three nearest ones in the direction of the trade
        near = [(b - 512) * span for b in (range(tick // span + 512, -1, -1) if down else range(tick // span + 512, 1024)) if bits >> b & 1][:3]
        a = [(self.me, 1, 1), (_key(d, 9), 0, 0), (self.pool, 0, 1), (i[0], 0, 1), (o[0], 0, 1), (vault[i[1]], 0, 1), (vault[o[1]], 0, 1), (_key(d, 201), 0, 1),
             (SOL_TOKEN, 0, 0), (SOL_TOKEN22, 0, 0), (SOL_MEMO, 0, 0), (i[1], 0, 0), (o[1], 0, 0),
             (sol_pda([b"pool_tick_array_bitmap_extension", pk], SOL_CLMM), 0, 1)]
        a += [(sol_pda([b"tick_array", pk, t.to_bytes(4, "big", signed=True)], SOL_CLMM), 0, 1) for t in near]
        return SOL_CLMM, a, bytes.fromhex("2b04ed0b1ac91e62") + _u64(amount) + _u64(0) + bytes(16) + b"\1"

    def _orca(self, buy: bool, amount: int) -> Tuple[str, List[Tuple[str, int, int]], bytes]:
        d, (i, _) = self.data, self._sides(buy)
        ma, mb = _key(d, 101), _key(d, 181)
        a_to_b, side = i[1] == ma, {self.mint: (self.my_token, self.prog), self.quote: (self.my_quote, SOL_TOKEN)}
        tick, span = int.from_bytes(d[81:85], "little", signed=True), 88 * int.from_bytes(d[41:43], "little")
        tick += 0 if a_to_b else span // 88                               # upwards, the first array may already be used up
        pk = b58decode(self.pool)
        a = [(side[ma][1], 0, 0), (side[mb][1], 0, 0), (SOL_MEMO, 0, 0), (self.me, 1, 1), (self.pool, 0, 1), (ma, 0, 0), (mb, 0, 0), (side[ma][0], 0, 1),
             (_key(d, 133), 0, 1), (side[mb][0], 0, 1), (_key(d, 213), 0, 1)]
        a += [(sol_pda([b"tick_array", pk, str(t).encode()], SOL_ORCA), 0, 1) for t in self._ticks(tick, span, a_to_b)]
        a.append((sol_pda([b"oracle", pk], SOL_ORCA), 0, 1))
        limit = 4295048016 if a_to_b else 79226673515401279992447579055
        return SOL_ORCA, a, bytes.fromhex("2b04ed0b1ac91e62") + _u64(amount) + _u64(0) + limit.to_bytes(16, "little") + bytes([1, a_to_b, 0])

    def run(self, sell: int = 0) -> Dict[str, Any]:
        """Buy, and sell `sell` units when given. {'err', 'at' (failing step), 'token', 'quote'}: balances afterwards."""
        me = self.me
        steps = [("setup", (SOL_ATA, [(me, 1, 1), (sol_ata(me, mt, pr), 0, 1), (me, 0, 0), (mt, 0, 0), (SOL_SYSTEM, 0, 0), (pr, 0, 0)], b"\1"))
                 for mt, pr in ((self.quote, SOL_TOKEN), (self.mint, self.prog))]
        steps.insert(0, ("setup", ("ComputeBudget111111111111111111111111111111", [], b"\2" + (1_400_000).to_bytes(4, "little"))))
        if self.quote == SOL_WRAPPED:
            steps += [("setup", (SOL_SYSTEM, [(me, 1, 1), (self.my_quote, 0, 1)], b"\2\0\0\0" + _u64(self.amount))), ("setup", (SOL_TOKEN, [(self.my_quote, 0, 1)], b"\x11"))]
        steps.append(("buy", self.swap(True, self.amount)))
        if sell:
            steps.append(("sell", self.swap(False, sell)))
        raw = sol_transaction(me, [s[1] for s in steps])
        if len(raw) > 1232:
            raise RuntimeError("the trade does not fit in one transaction")
        r = _sol_rpc("simulateTransaction", [base64.b64encode(raw).decode(), {
            "encoding": "base64", "sigVerify": False, "replaceRecentBlockhash": True, "commitment": "processed",
            "accounts": {"encoding": "base64", "addresses": [self.my_token, self.my_quote, me]}}])["value"]
        err, at = r.get("err"), None
        if err:
            n = (err.get("InstructionError") or [None])[0] if isinstance(err, dict) else None
            at = steps[n][0] if isinstance(n, int) and n < len(steps) else "setup"
        bal = []
        accs = r.get("accounts") or [None, None, None]
        for x in accs[:2]:
            b = base64.b64decode(x["data"][0]) if x else b""
            bal.append(int.from_bytes(b[64:72], "little") if len(b) >= 72 else 0)
        # the pump.fun curve pays in native SOL, the exchanges in the wrapped coin
        paid = int((accs[2] or {}).get("lamports") or 0) if self.venue.startswith("pump.fun") else bal[1]
        return {"err": err, "at": at, "quote": paid, "token": bal[0], "log": " ".join(r.get("logs") or [])[-3000:]}


def solana_trade_sim(mint: str, pool: Optional[Dict[str, Any]], program: str, own_code: bool = False) -> Dict[str, Any]:
    """Same shape as build_trade_sim(). Failures that are ours, not the token's, end as tested=False."""
    out: Dict[str, Any] = {"tested": False, "size": "0.2 SOL", "method": "simulateTransaction on live chain state; nothing was signed or spent"}
    if not pool or own_code:
        out["why"] = "the token runs its own code on a transfer" if own_code else "no pool on the exchanges we simulate"
        return out
    if pool["depth_usd"] < 2 * SIM_MIN_POOL_USD:
        out["why"] = "the deepest pool holds under ${:,.0f}".format(SIM_MIN_POOL_USD)
        return out
    s = SolanaSim(mint, pool, program)
    if s.quote == SOL_USDC:
        out["size"] = "15 USDC"
    start = [int.from_bytes(base64.b64decode(a["data"][0])[64:72], "little") if a else 0 for a in _sol_accounts([s.my_token, s.my_quote])]
    b = s.run()
    if b["err"]:
        frozen = "frozen" in b["log"].lower()
        if b["at"] != "buy" or not frozen:               # a changed program interface looks the same as a refusal: say nothing
            out["why"] = "the purchase could not be simulated on {}".format(pool["venue"])
            return out
    out.update({"tested": True, "venue": pool["venue"], "pool": pool["pool"], "quote": pool["quote"], "pool_quote_usd": pool["depth_usd"] / 2,
                "buy_ok": not b["err"] and b["token"] > start[0], "sell_ok": None})
    if not out["buy_ok"]:
        out["buy_error"] = "the buyer's token account is frozen"
        return out
    # the pool moves between the two runs, so sell a little less than the first run bought, and try again before believing a refusal
    for share in (0.97, 0.9, 0.8):
        r = s.run(int((b["token"] - start[0]) * share))
        if not r["err"]:
            break
        b = s.run()
        if b["err"]:
            return {"tested": False, "size": out["size"], "method": out["method"], "why": "the sale could not be simulated"}
    # only a refusal by the token itself counts; an error in the exchange's program is more likely a mistake in our trade
    refused = "frozen" in r["log"].lower() or any(
        re.search("Program {} failed(?!: custom program error: 0x1\\b)".format(p), r["log"]) for p in (SOL_TOKEN, SOL_TOKEN22))   # 0x1 = balance too low
    if r["err"] and not (r["at"] == "sell" and refused):
        return {"tested": False, "size": out["size"], "method": out["method"], "why": "the sale could not be simulated"}
    out["sell_ok"] = not r["err"] and r["quote"] > b["quote"]
    if not out["sell_ok"]:
        out["sell_error"] = "the token account is frozen" if "frozen" in r["log"].lower() else "the token refused the transfer" if refused else "the sale paid nothing"
        return out
    out["round_trip_loss_pct"] = round(100 * (1 - (r["quote"] - b["quote"]) / share / s.amount), 2)
    out["buy_tax_pct"] = out["sell_tax_pct"] = None
    return out


