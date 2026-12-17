# Dependency gate for CI

Checks pinned dependencies against GitHub-reviewed advisories ranked with CISA KEV and EPSS
(`/v1/package-risk`, about $0.003 each over x402, USDC on Base, no account or API key).
Fails the build on `patch_now` (or `patch_soon` with `--strict`). A `--max` cap bounds spend per run.

```yaml
# GitHub Actions step
- run: pip install "x402[evm,requests]" && python examples/dependency-gate/agent.py requirements.txt --max 30
  env: { X402_PRIVATE_KEY: ${{ secrets.X402_PRIVATE_KEY }} }   # small dedicated wallet
```
