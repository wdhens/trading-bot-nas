# Dutch public EV charging: free sample (9 Dec 2026)

*Informational only. Prices are public ad-hoc tariffs, not what an individual driver with a subscription pays.*

Snapshot of the national NDW open-data files (locations and tariffs, OCPI format), downloaded 9 Dec 2026 around 19:20 CET.

## National picture

- **Locations:** 89,492. **Charge points (EVSEs):** 224,647.
- **Type:** 214,495 AC three-phase, 2,995 AC single-phase and 7,854 DC fast connectors (3.5% of connectors are DC).
- **Status as published:** 133,203 available, 68,786 charging, 11,654 unknown, 5,503 removed, 2,980 inoperative, 2,417 out of order. A third of points showing "charging" at once looks high for an evening snapshot, so treat the status values as indicative; operators update at different speeds.

## Ad-hoc price per kWh

Only simple tariffs counted (one price element, no time-of-day or other restrictions, no per-minute fee), 97,158 of 110,477 tariffs.

| | EUR/kWh |
|---|---|
| 10th percentile | 0.275 |
| Median | 0.41 |
| 90th percentile | 0.62 |

Median by city (connectors with a simple tariff in brackets):

| City | Median EUR/kWh |
|---|---|
| Zwolle | 0.349 (915) |
| Nijmegen | 0.349 (723) |
| Rotterdam | 0.37 (7,784) |
| Amsterdam | 0.39 (7,745) |
| Arnhem | 0.399 (1,138) |
| Almere | 0.40 (996) |
| Eindhoven | 0.43 (797) |
| Den Haag | 0.45 (432) |
| Utrecht | 0.47 (4,423) |
| Tilburg | 0.49 (396) |
| Breda | 0.508 (577) |
| Dordrecht | 0.52 (255) |

## What it could mean

The spread between the cheapest and most expensive public ad-hoc tariffs is wide, so where you charge matters. To weigh this against charging at home, compare with the price in your own energy contract; this sample does not include home prices.

## Caveats

- Complex tariffs (time-of-day, parking fees, session fees) are excluded.
- A charge point's tariff can change at any time; NDW states the data is provided as is and may be incomplete.
- City medians use the city name published by operators; spelling variants may split a city.

## Source and licence

NDW (Nationale Databank Wegverkeersgegevens), Open Data, CC0 1.0 under NDW's general terms of 23 Oct 2026 (opendata.ndw.nu). The opendata.ndw.nu download page links to these terms (checked 14 Dec 2026). Attribution is not required but credited. Aggregates computed by script; text drafted by Claude.
