# Cheapest-time energy agent (EU / NL)

**Stopped in December 2026.** The power price feeds behind this example are no longer for sale: it is not clear that we may sell
the power exchange prices. The code stays as an example of an x402 buyer.

A small agent you can copy: "when should I charge the EV or run the washing machine?" It reads live
day-ahead electricity prices and tells you to start now or wait, when to start, and roughly what you save.

- Netherlands: hourly prices, cheapest 1-4 hour window ahead (`/v1/nl-energy`).
- 20 EU bidding zones such as DE-LU, BE, FR, AT, NO2 and SE3: now vs the cheapest 3-hour block (`/v1/eu-energy?zone=DE-LU`).
- Pays per answer over [x402](https://x402.org) in USDC on Base, about $0.005. No account or API key.
  You are only charged when the answer is delivered: bad input is refused before payment and upstream
  failures are not settled.

## Run

```bash
pip install "x402[evm,requests]"
export X402_PRIVATE_KEY=0x...   # a small hot wallet with a little USDC on Base
python agent.py --kwh 30 --hours 3               # NL, EV top-up of 30 kWh
python agent.py --zone DE-LU --kwh 1 --hours 2   # Germany, washing machine
python agent.py --free                           # free NL teaser via MCP, no wallet
```

Example output:

```
Wait: start at 2026-12-07 13:00 (Amsterdam time) (0.070 vs 0.120 EUR/kWh now, wholesale). Saves about EUR 1.50 on 30 kWh before VAT.
```

## Home automation: evcc, Home Assistant, EMHASS (no ENTSO-E token)

Run a small local price server. It buys one fresh answer every 6 hours (about $0.02 a day) and serves
the slots ahead in memory, so evcc, Home Assistant or EMHASS never need an ENTSO-E sign-up:

```bash
python agent.py --serve 8402 --zone NL      # or DE-LU, BE, AT, FR, NO2, SE3 ...
curl http://127.0.0.1:8402/evcc             # [{"start": "...Z", "end": "...Z", "value": 0.0712}, ...]
```

**evcc** (`evcc.yaml`, custom tariff; values are wholesale EUR/kWh):

```yaml
tariffs:
  currency: EUR
  grid:
    type: custom
    forecast:
      source: http
      uri: http://127.0.0.1:8402/evcc
```

Add your supplier markup and VAT in evcc or with a `jq` formula if you want all-in prices.

**Home Assistant** (`configuration.yaml`, REST sensor with the slots as an attribute):

```yaml
rest:
  - resource: http://127.0.0.1:8402/ha
    scan_interval: 900
    sensor:
      - name: "Day-ahead price"
        unique_id: day_ahead_price
        value_template: "{{ value_json.now }}"
        unit_of_measurement: "EUR/kWh"
        json_attributes: [slots, zone]
```

**EMHASS** (pass the forecast at optimisation time; trim or resample to your `optimization_time_step` and horizon):

```yaml
rest_command:
  emhass_dayahead:
    url: http://localhost:5000/action/dayahead-optim
    method: POST
    content_type: application/json
    payload: >
      {"load_cost_forecast": {{ (state_attr('sensor.day_ahead_price', 'slots') | map(attribute='value') | list)[:48] | tojson }}}
```

The server binds to 127.0.0.1 (set `BIND=0.0.0.0` to reach it from another box on your LAN) and keeps nothing on disk.

## Use it in your own agent

- HTTP: `GET https://strawberryking.synology.me/v1/eu-energy?zone=DE-LU` answers 402 with the price; any x402 client pays and retries.
- MCP (free teaser): `POST https://strawberryking.synology.me/mcp`, tool `nl_energy_cheapest_hours`.
- One question: `GET /v1/ask?q=energy DE-LU` returns a single compact answer with source and licence.
- Catalog: `/llms.txt`, `/openapi.json`, `/v1/feeds`.

Prices are wholesale day-ahead (Energy-Charts, Fraunhofer ISE, CC BY 4.0). Your contract adds taxes and
supplier markup. Data only, not advice. MIT licence for this example.
