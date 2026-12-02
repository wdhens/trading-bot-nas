# NL tax parameters: NAS integration (code merged into pay server 3.21.0; routes hidden)

Nothing below has been done. The pay-server code is not on this PC, so the deploy happens on the NAS by the owner (or a session there). Same pattern as `kev-lookup`.

## What is in this package
- `nl_tax_api.py`: standard library only. `validate_request(route, params)` and `Catalog(data_dir).handle(route, params)`.
- `tests/test_nl_tax_api.py`: 4 tests (validation, year → law version, verified-only default, tables, changes).

## Data
- Produced on the laptop by `bwb_tax.py` / `bwb_watch.py` (daily via `paper-s3\run-track.ps1` → `daily.py`).
- Lands in `SynologyDrive\legal-data\nl-tax`, which Synology Drive syncs to the NAS. Point `Catalog` at the NAS copy of that folder (read-only). Reload when a new file appears.
- Size: ~200-400 KB per law version.

## Routes and prices (proposal)
| Route | Price | Notes |
|---|---|---|
| `GET /v1/nl-tax/laws` | free | coverage and versions; lets agents discover what exists |
| `GET /v1/nl-tax/parameters?law=ib&year=2026&q=arbeidskorting` | $0.003 | verified only; `&include=unverified` adds needs_review items, clearly marked |
| `GET /v1/nl-tax/table?law=ib&year=2026&article=2.10` | $0.003 | exact tables from the XML (rate brackets) |
| `GET /v1/nl-tax/changes?law=ib&from=2026&to=2027` | $0.01 | what changed per article, exact number diff |

`law` ∈ ib, lb, ob, vpb, awr. Call `validate_request` before the x402 payment check; a 400 has no PAYMENT-REQUIRED header and costs nothing.

## Deploy steps (one owner "yes")
1. Copy `nl_tax_api.py` next to the existing feeds; change no existing feed.
2. Add the 4 routes; `laws` without payment.
3. Run the tests with the NAS's Python.
4. One paid test call per route (blockchain transaction: owner's call) so the Bazaar lists them.
5. Add to `/v1/feeds`, `/openapi.json`, `/llms.txt`, `/.well-known/x402`.
6. Review after 60 days (l30DaysUniquePayers); roll back if 0.

## Listing text (for llms.txt / Bazaar)
"Dutch tax parameters for agents: income tax (box 1/2/3 rates and brackets), tax credits (algemene heffingskorting, arbeidskorting ...), wage tax, VAT, corporate tax and procedural deadlines, per tax year. Every value is quoted verbatim from the official law text (wetten.overheid.nl) with article, law version and source publication; rate tables parsed exactly. Year-over-year changes. Not tax advice."
Tags: netherlands, dutch tax, belasting, income tax, heffingskorting, box 3, btw, vat, tax rates 2026, tax rates 2027, aangifte.

## Launch timing
Best moment: right after the 2027 versions appear in BWB (around 1 January), before the filing season (Feb-May).

## Status (2026-12-02)
The code lives in `releases/pay-20261202-1730/nas_pay_server.py` (section "NL TAX PARAMETERS"), so the daily
`pay_tick` update installs it without any change to the updater. Data directory: env `NL_TAX_DATA_DIR`
(default `/volume1/homes/admin/Drive/legal-data/nl-tax`, UNVERIFIED: set the env var if Synology Drive syncs elsewhere); the
directory is only read. Without data the paid routes fail before settlement (nobody is charged) and `/v1/nl-tax/laws` lists empty versions.
Routes are NOT in `/v1/feeds`, `/openapi.json`, `/llms.txt` or `/.well-known/x402`: step 5 above is still open.
Tests: `pay-server/tests/test_nl_tax.py`.
