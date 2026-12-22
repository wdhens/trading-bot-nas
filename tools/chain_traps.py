"""Do we catch tokens that are KNOWN to be traps? The random samples of chain_accuracy.py hold almost none, so they only show false alarms.

    python3 tools/chain_traps.py <chain> [--out result.json]

Rules, fixed on 2026-12-22 before the first run:
  set      at least 20 tokens per chain in tools/traps/<chain>.json. Each comes from a source that does not use our check: a freeze that was
           really carried out on chain, sales that failed on chain, or a honeypot label of an outside tool. The source is noted per token.
  counts   only tokens that still have a readable pool on an exchange we cover. This is decided by the pool alone, before the verdict is read.
  caught   our answer says that the token cannot be bought or sold, that trading costs 50% or more, or that holders ARE frozen. "The issuer
           could freeze" is not enough: thousands of honest tokens have that too. "Not tested" counts as missed.
  pass     at least 90% caught, and the false alarms in chain_accuracy.py stay within its limits. Below 20 tokens there is no pass.
"""
