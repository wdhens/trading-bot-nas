# Edge ledger (prototype)

Signed, hash-chained archive of free public sources plus pre-registered NL day-ahead price forecasts.
Stdlib only. Writes to `$EDGE_LEDGER_DIR` (default `/mnt/project-files/edge-ledger`, the NAS share).
No payments, no accounts, no pay-server changes. Run daily from Task Scheduler:

    python3 ledger.py snapshot   # any time
    python3 ledger.py forecast   # after 14:00 Amsterdam
    python3 ledger.py score
    python3 ledger.py verify

The public key is in `PUBKEY.txt`; the private seed `key.seed` never leaves the share. Test: `python3 test_ledger.py`.
Design notes and kill rules: /mnt/project-files/web3-income/EDGE_IDEAS_2026-12-07.md
