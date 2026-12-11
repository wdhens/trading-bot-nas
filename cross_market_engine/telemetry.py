"""Demand and learning ledger for the cross-market engine: one SQLite file, nothing else.
Wallets are stored only as a salted HMAC-SHA256 (salt kept next to the DB, never published). Owner and canary
wallets are flagged is_owner_or_canary=1 and left out of every commercial number. Logging never raises."""
import hashlib
import hmac
import os
import secrets
import sqlite3
import threading
import time

EVENTS = ("request", "challenge", "settlement", "delivery", "error")
_LOCK = threading.Lock()
SCHEMA = """CREATE TABLE IF NOT EXISTS events (
  timestamp_utc TEXT NOT NULL, event_type TEXT NOT NULL, mode TEXT, region TEXT, wallet_hmac TEXT,
  is_owner_or_canary INTEGER NOT NULL DEFAULT 0, amount_usdc REAL NOT NULL DEFAULT 0, settled INTEGER NOT NULL DEFAULT 0,
  latency_ms INTEGER, quality_status TEXT, discovery_source_hint TEXT NOT NULL DEFAULT 'unknown')"""


class Ledger:
    def __init__(self, db_path, owner_wallets=()):
        self.db_path = db_path
        self.owner = {w.lower() for w in owner_wallets if w}
        os.makedirs(os.path.dirname(db_path) or ".", exist_ok=True)
        salt_path = os.path.join(os.path.dirname(db_path) or ".", "wallet_salt.bin")
        if not os.path.exists(salt_path):
            with open(salt_path, "wb") as fh:
                fh.write(secrets.token_bytes(32))
        with open(salt_path, "rb") as fh:
            self._salt = fh.read()
        with _LOCK, sqlite3.connect(db_path) as c:
            c.execute(SCHEMA)
            c.execute("CREATE INDEX IF NOT EXISTS ev_ts ON events(timestamp_utc)")

    def wallet_hmac(self, wallet):
        if not wallet:
            return None
        return hmac.new(self._salt, wallet.lower().encode(), hashlib.sha256).hexdigest()

    def log(self, event_type, mode=None, region=None, wallet=None, canary=False, amount_usdc=0.0, settled=False,
            latency_ms=None, quality_status=None, hint="unknown", now=None):
        try:
            if event_type not in EVENTS:
                return False
            owner = 1 if canary or (wallet and wallet.lower() in self.owner) else 0
            row = (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now or time.time())), event_type, mode, region,
                   self.wallet_hmac(wallet), owner, float(amount_usdc or 0), 1 if settled else 0,
                   int(latency_ms) if latency_ms is not None else None, quality_status, (hint or "unknown")[:60])
            with _LOCK, sqlite3.connect(self.db_path) as c:
                c.execute("INSERT INTO events VALUES (?,?,?,?,?,?,?,?,?,?,?)", row)
            return True
        except Exception:  # noqa: BLE001 - telemetry must never break an answer
            return False


def discovery_hint(query_ref, header_ref):
    """'unknown' unless the caller says where it found us (?ref= or X-Ref / Referer header)."""
    v = (query_ref or header_ref or "").strip()
    return v[:60] if v else "unknown"
