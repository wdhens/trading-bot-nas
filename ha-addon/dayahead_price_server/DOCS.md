# Day-ahead price server

Live EU day-ahead electricity prices for evcc, Home Assistant and EMHASS, without an ENTSO-E token.

The add-on buys one fresh answer every 6 hours from Agent Data Desk over x402 (USDC on Base, about
$0.005 each, so about $0.02 a day) and serves the price slots ahead on port 8402. It keeps nothing on disk.

## Setup

1. Make a new, small hot wallet and put a few USDC on Base in it ($1 lasts about 7 weeks). Never use your main wallet.
2. In the Configuration tab, set the zone (NL, DE-LU, BE, AT, FR, NO2, SE3 ...) and paste that wallet's private key.
3. Start the add-on. Check `http://homeassistant.local:8402/ha` in a browser.

You are only charged when an answer is delivered. Upstream failures are never settled.

## Share my readings (beta, opt-in, off by default)

Turn on `share_readings` and pick your sensors (solar power + kWp, grid voltage, outside temperature).
Every 15 minutes the add-on sends one rounded reading for your bidding zone, signed with a key kept in this
add-on's own data folder. It sends no address, no entity names and no account. The server keeps only zone-level
medians and sells them as the beta feed `/v1/home-solar` under CC BY 4.0. Readings that look wrong
(night-time solar, out-of-range values, bad signature) are refused. Turn it off at any time.

**Give-to-get:** while you share (zones NL, BE, DE-LU, FR, AT, DK1, DK2), the prices are free: after about
6 hours of accepted readings the add-on signs its price requests with the same key and pays nothing, up to 96
answers a day. You can then leave the wallet empty. Check your status at
`https://strawberryking.synology.me/contribute?node=<first 16 hex of sha256(public key)>`. Your readings stay yours:
the feed is CC BY 4.0, so you can always take the data elsewhere.

## evcc

```yaml
tariffs:
  currency: EUR
  grid:
    type: custom
    forecast:
      source: http
      uri: http://homeassistant.local:8402/evcc
```

## Home Assistant sensor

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

## EMHASS

```yaml
rest_command:
  emhass_dayahead:
    url: http://localhost:5000/action/dayahead-optim
    method: POST
    content_type: application/json
    payload: >
      {"load_cost_forecast": {{ (state_attr('sensor.day_ahead_price', 'slots') | map(attribute='value') | list)[:48] | tojson }}}
```

Trim or resample the slots to your `optimization_time_step` and horizon.

Prices are wholesale (Energy-Charts, Fraunhofer ISE, CC BY 4.0). Your contract adds taxes and supplier markup.
Source: https://github.com/wdhens/trading-bot-nas/tree/main/examples/energy-agent (MIT).
