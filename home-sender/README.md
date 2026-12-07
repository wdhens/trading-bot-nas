# Home solar sender (NAS)

Sends this home's solar output as signed, zone-level readings to the pay server's `/contribute`
(beta feed `/v1/home-solar`), without Home Assistant. `pay_tick.py` downloads `home_sender.py`
(pinned by sha256) and runs it every 5 minutes once `HOME_SOLAR_SOURCE` is set in the DSM task.

Only `solar_w_per_kwp` and, if a HomeWizard P1 is found, `voltage_v` leave the script. No address, no account.

## Enphase + HomeWizard P1 setup (DSM > Control Panel > Task Scheduler > task "pay-server" > Edit > Task Settings)

Add these lines above the existing command:

```
export HOME_SOLAR_SOURCE=enphase
export HOME_SOLAR_KWP=4.2          # your system size in kWp (Enphase app: System > size)
export ENVOY_TOKEN=...             # owner token from https://entrez.enphaseenergy.com (valid 1 year)
```

Optional: `ENVOY_HOST=192.168.0.x` and `HOME_P1_HOST=192.168.0.y` (found automatically otherwise),
`HOME_P1_HOST=off` to skip voltage. For the P1, turn on "Local API" in the HomeWizard Energy app
(Settings > Meters > P1 meter).

Status: last line `home solar ...` in `pay-server-STATUS.txt`. Key: `web3_node/home-sender/key.seed` (not a wallet).
