# ─────────────────────────────────────────────────────────────
# 3.118.0 TON. Every holder of a TON token has their own small contract, and its code decides whether tokens may leave. So the
# test asks the only question that counts: can somebody who holds this token sell it today? We take real holders with an ordinary
# wallet, write the message a sale on STON.fi would need, and let a public node work out what would happen (emulation, signature
# not checked). Nothing is signed or sent. The purchase is tried the same way from a wallet that holds enough TON.
# ─────────────────────────────────────────────────────────────
TON_API = os.getenv("TON_API_URL", "https://toncenter.com/api")
TON_STONFI = "https://api.ston.fi/v1"
TON_NATIVE = "EQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAM9c"
TON_SIM_TON = 3
TON_WALLETS = {"wallet v3 r1": 3, "wallet v3 r2": 3, "wallet v4 r1": 4, "wallet v4 r2": 4, "wallet v5 r1": 5}
_TON_GATE = {"lock": threading.Lock(), "last": 0.0}      # the free service allows one question per second


class TonCell:
    """Bits and references, enough to write a message (the network's own data format)."""

    def __init__(self) -> None:
        self.bits, self.refs = "", []                    # type: str, List[TonCell]

    def u(self, n: int, size: int) -> "TonCell":
        self.bits += format(int(n), "0{}b".format(size)) if size else ""
        return self

    def coins(self, n: int) -> "TonCell":
        k = (int(n).bit_length() + 7) // 8
        return self.u(k, 4).u(n, 8 * k)

    def addr(self, a: str) -> "TonCell":
        wc, h = ton_raw(a).split(":")
        return self.u(0b100, 3).u(int(wc) & 0xFF, 8).u(int(h, 16), 256)

    def ref(self, c: "TonCell") -> "TonCell":
        self.refs.append(c)
        return self

    def boc(self) -> str:
        order: List[TonCell] = []

        def walk(c: "TonCell") -> None:                  # parents before children; every cell here is used once
            order.append(c)
            for r in c.refs:
                walk(r)
        walk(self)
        at, body = {id(c): i for i, c in enumerate(order)}, b""
        for c in order:
            n, bits = len(c.bits), c.bits
            if n % 8:
                bits += "1" + "0" * (7 - n % 8)
            body += bytes([len(c.refs), n // 8 + (n + 7) // 8]) + (int(bits, 2).to_bytes(len(bits) // 8, "big") if bits else b"") + \
                bytes(at[id(r)] for r in c.refs)
        head = bytes.fromhex("b5ee9c72") + bytes([1, 2, len(order), 1, 0]) + len(body).to_bytes(2, "big") + b"\0"
        return base64.b64encode(head + body).decode()


def ton_raw(addr: str) -> str:
    """Friendly (EQ.., UQ..) or raw address to raw 0:hex. ValueError when it is neither."""
    if re.fullmatch(r"(0|-1):[0-9a-fA-F]{64}", addr):
        return addr.split(":")[0] + ":" + addr.split(":")[1].lower()
    if not re.fullmatch(r"[A-Za-z0-9_\-+/]{48}", addr):
        raise ValueError("not a TON address")
    b = base64.b64decode(addr.replace("-", "+").replace("_", "/"))
    if binascii.crc_hqx(b[:34], 0) != int.from_bytes(b[34:], "big") or b[0] & 0x7F not in (0x11, 0x51):
        raise ValueError("not a TON address")
    return "{}:{}".format(-1 if b[1] == 0xFF else b[1], b[2:34].hex())


def ton_friendly(addr: str) -> str:
    wc, h = ton_raw(addr).split(":")
    b = bytes([0x11, int(wc) & 0xFF]) + bytes.fromhex(h)
    return base64.urlsafe_b64encode(b + binascii.crc_hqx(b, 0).to_bytes(2, "big")).decode()


def _ton_get(url: str, body: Any = None) -> Dict[str, Any]:
    for wait in (0.0, 1.5, 3.0):
        with _TON_GATE["lock"]:
            time.sleep(max(0.0, wait, _TON_GATE["last"] + 1.05 - time.time() if url.startswith(TON_API) else 0.0))
            if url.startswith(TON_API):
                _TON_GATE["last"] = time.time()
        req = urllib.request.Request(url, None if body is None else json.dumps(body).encode(), {"Content-Type": "application/json", "User-Agent": UA})
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                return json.loads(r.read(4_000_000))
        except urllib.error.HTTPError as exc:
            if exc.code != 429:
                raise RuntimeError("ton service: HTTP {}".format(exc.code))
    raise RuntimeError("ton service is busy")


def ton_message(wallet: Dict[str, Any], to: str, value: int, payload: TonCell) -> str:
    """The message a wallet owner would send to make their wallet pay `value` to `to` with this payload. Unsigned."""
    inner = TonCell().u(0b011000, 6).addr(to).coins(value).u(0, 1 + 4 + 4 + 64 + 32).u(0, 1).u(1, 1).ref(payload)
    kind, now = TON_WALLETS[wallet["wallet_type"]], int(time.time()) + 300
    if kind == 5:
        acts = TonCell().u(0x0EC3C86D, 32).u(3, 8).ref(TonCell()).ref(inner)
        body = TonCell().u(0x7369676E, 32).u(wallet["wallet_id"] & 0xFFFFFFFF, 32).u(now, 32).u(wallet["seqno"], 32).u(1, 1).ref(acts).u(0, 1).u(0, 512)
    else:
        body = TonCell().u(0, 512).u(wallet["wallet_id"], 32).u(now, 32).u(wallet["seqno"], 32)
        body = (body.u(0, 8) if kind == 4 else body).u(3, 8).ref(inner)
    return TonCell().u(0b1000, 4).addr(wallet["address"]).coins(0).u(0, 1).u(1, 1).ref(body).boc()


def ton_swap_payload(q: Dict[str, Any], user: str, min_out: int = 1) -> TonCell:
    """What STON.fi's router expects with the tokens it receives."""
    if q["router"]["major_version"] == 1:
        return TonCell().u(0x25938561, 32).addr(q["ask_jetton_wallet"]).coins(min_out).addr(user).u(0, 1)
    more = TonCell().coins(min_out).addr(user).coins(0).u(0, 1).u(10, 16).u(0, 2)
    return TonCell().u(0x6664DE2A, 32).addr(q["ask_jetton_wallet"]).addr(user).addr(user).u(int(time.time()) + 900, 64).ref(more)


def ton_quote(offer: str, ask: str, units: int) -> Optional[Dict[str, Any]]:
    try:
        q = _ton_get("{}/swap/simulate?offer_address={}&ask_address={}&units={}&slippage_tolerance=0.5".format(TON_STONFI, offer, ask, units), {})
    except RuntimeError as exc:
        if "HTTP 4" in str(exc):                         # no route
            return None
        raise
    return q if (q.get("router") or {}).get("major_version") in (1, 2) else None


def ton_emulate(boc: str) -> Dict[str, Any]:
    return _ton_get(TON_API + "/emulate/v1/emulateTrace", {"boc": boc, "ignore_chksig": True, "include_code_data": False, "with_actions": True,
                                                            "include_address_book": False, "include_metadata": False})
