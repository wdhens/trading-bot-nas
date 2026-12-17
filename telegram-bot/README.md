# Telegram alert bot (Agent Data Desk)

Paid data-alert bot. Runs on the NAS, started by `pay_tick.py` when `TELEGRAM_BOT_TOKEN` is set in the DSM "pay-server" task.

- Alerts: stablecoin depegs (DefiLlama), extreme Binance perp funding, Fear & Greed zone changes, daily digest 07:00 UTC.
- Money: Telegram Stars subscription (150 Stars / 30 days, `TG_PRICE_STARS`), 3-day free trial (`/trial`). Stars are the only
  payment method Telegram allows for digital goods in bots. Payout: Stars -> TON via Fragment (min 1,000 Stars, ~21 day hold) to the owner's TON wallet.
- Free teaser: optional channel (`TG_FREE_CHANNEL`) gets alerts after a 60 min delay plus the digest.
- Env: `TELEGRAM_BOT_TOKEN` (required), `TG_FREE_CHANNEL`, `TG_ADMIN_ID` (payment pings, `/stats`), `TG_PRICE_STARS`, `TG_TRIAL_DAYS`, `TG_FREE_DELAY_MIN`.
- State: `telegram-bot/state.json`, `payments.jsonl`, `bot.log` next to pay_tick.py. Stores only Telegram ids and expiry.
- Data alerts only, no advice wording. Park rule: no paying subscriber 8 weeks after go-live (stop the task env var).
- Not built: liquidation alerts (no free liquidation source found; Binance forceOrder is websocket-only).
- Tests: `python3 -m unittest telegram-bot/tests/test_tg_bot.py`
