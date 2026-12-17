---
license: cc-by-4.0
pretty_name: Agent Data Samples (EU power prices, ECB FX, CISA KEV and advisories)
language:
- en
tags:
- electricity-prices
- day-ahead
- europe
- netherlands
- fx
- cve
- cisa-kev
- epss
- x402
- mcp
- ai-agents
size_categories:
- n<1K
configs:
- config_name: eu-energy
  data_files: "snapshots/eu-energy_*.json"
- config_name: fx
  data_files: "snapshots/fx_*.json"
- config_name: security-changes
  data_files: "snapshots/security-changes_*.json"
---

# Agent Data Samples

Free sample answers from three of the pay-per-call feeds at `https://strawberryking.synology.me` (x402, USDC on Base, no API key). Files in `snapshots/` are raw JSON answers saved on the date in the filename, in the exact shape an agent receives. They show what the paid feeds return so you can test your parser before integrating.

| File | Feed | What it is | Source and licence |
|---|---|---|---|
| `eu-energy_<date>.json` | `/v1/eu-energy` | EU day-ahead wholesale electricity prices by country (EUR/kWh, now, average, min, max, cheapest 3h window) | Energy-Charts (Fraunhofer ISE); data CC BY 4.0 Bundesnetzagentur / SMARD.de |
| `fx_<date>.json` | `/v1/fx` | EUR reference rates with 1-day change | European Central Bank euro foreign exchange reference rates (reuse permitted with source acknowledgement) |
| `security-changes_<date>.json` | `/v1/security-changes` | CVEs newly added to CISA KEV and new GitHub-reviewed critical/high advisories, with EPSS | CISA KEV (CC0); EPSS by FIRST (https://www.first.org); GitHub Advisory Database (CC BY 4.0) |

Attribution: please credit the sources above when you reuse the data. The packaging and structure are released under CC BY 4.0.

## Live feeds

- Catalog: `https://strawberryking.synology.me/v1/feeds`, agent instructions: `https://strawberryking.synology.me/llms.txt`
- MCP: `https://strawberryking.synology.me/mcp` (registry name `io.github.wdhens/paid-data-feeds`)
- Free trial answers: send header `X-Trial: 1`.

Snapshots are samples, not a guaranteed time series. Not financial advice.
