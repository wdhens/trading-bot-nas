# Stroomprijs NL for Home Assistant (free)

Dynamic Dutch electricity price in Home Assistant, no account, no API key, no cost.

Sensors: price now (excl./incl. VAT), start of the cheapest 3-hour window, and a binary sensor
`Goedkoopste 3 uur actief` that is on during that window. Use it to start the washing machine, charge the EV or the home battery.

## Install (HACS)
HACS > Integrations > three dots > Custom repositories > add this repository (category Integration) > install > restart >
Settings > Devices & services > Add integration > "Stroomprijs NL".

## Example automation
```yaml
alias: Wasmachine in goedkoopste uren
trigger:
  - platform: state
    entity_id: binary_sensor.stroomprijs_nl_goedkoopste_3_uur_actief
    to: "on"
action:
  - service: switch.turn_on
    target: {entity_id: switch.wasmachine}
```

## Want more?
The free sensors use one small public call (updated every 15 minutes). Hourly prices, 1/2/4 hour windows and
a home battery report (does a battery pay off on your usage?) are on https://strawberryking.synology.me/stroomprijs-vandaag
and https://strawberryking.synology.me/energie/thuisbatterij-na-saldering.

Data: Energy-Charts (Fraunhofer ISE) CC BY 4.0. Not financial advice. Prices are day-ahead market prices, excluding energy tax and supplier margin.
