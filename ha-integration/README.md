# Stroomprijs NL for Home Assistant (free)

Dynamic Dutch electricity price in Home Assistant, no account, no API key, no cost.

Sensors: price now (excl./incl. VAT), start of the cheapest 3-hour window, and a binary sensor
`Goedkoopste 3 uur actief` that is on during that window. Use it to start the washing machine, charge the EV or the home battery.

## Install (HACS)
HACS > Integrations > three dots > Custom repositories > add this repository (category Integration) > install > restart >
Settings > Devices & services > Add integration > "Stroomprijs NL".

Thinking about a home battery? Our own free calculator (in Dutch, no account) works out whether one pays off for you when net metering ends:
https://thuisbatterij-na-saldering.pages.dev/?c=ha

## Example automation
```yaml
alias: Wasmachine in goedkoopste uren
trigger:
  - platform: state
    entity_id: binary_sensor.goedkoopste_3_uur_actief
    to: "on"
action:
  - service: switch.turn_on
    target: {entity_id: switch.wasmachine}
```

## Where the prices come from
Your own Home Assistant asks the source: [Energy-Charts](https://api.energy-charts.info) (Fraunhofer ISE), and
[SMARD.de](https://www.smard.de/en/datennutzung) (Bundesnetzagentur) when Energy-Charts gives no price. Nothing runs through a server of ours.
It asks a few times a day at most while the prices are complete, and every half hour while one is missing.

The prices are for your own use at home. They are day-ahead market prices, without energy tax and supplier margin. Not financial advice.

The cheapest 3-hour window is fixed per day, so it does not move while it is running. After it has ended the sensor shows tomorrow's
window once those prices are out (usually early afternoon), and is unknown until then.

**Update from 0.1.0:** that version reads the price from our server, and that stops on 3 January 2027 at the latest. Update in HACS and
restart Home Assistant; your sensors and automations keep their names.

## Tell me what you'd use
Which extras would you actually use (hourly forecast, "start in X minutes" notification, per-device advice)? Vote in https://github.com/wdhens/stroomprijs-nl-ha/issues/1
