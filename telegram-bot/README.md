# Telegram alert bot (Agent Data Desk)

Free token checks for chats, and paid data alerts. Runs on the NAS, started by `pay_tick.py` when `TELEGRAM_BOT_TOKEN` is set in the DSM "pay-server" task.

- Alerts: stablecoin depegs (DefiLlama), extreme Binance perp funding, Fear & Greed zone changes, daily digest 07:00 UTC.
- Free token check: `/check <address>` in a group or in private, or `@bot <address>` in any chat (inline mode). It asks our own pay
  server on the same machine. At most 20 answers per chat per hour. Nobody in a group is stored; it only writes where it was added.
- Loan warnings (`/watch <wallet>`, trial or subscription): reads the loans about once an hour and warns at 20%, 10% and 5% of price
  fall left. The address is kept in `state.json` until `/unwatch`. At most 2 wallets per user and 40 in total (`TG_WATCH_TOTAL`).
- BotFather: `/newbot`, then `/setinline`. Leave privacy mode on: the bot then only sees commands, not the conversation.
- Money: Telegram Stars subscription (150 Stars / 30 days, `TG_PRICE_STARS`), 3-day free trial (`/trial`). Stars are the only
  payment method Telegram allows for digital goods in bots. Payout: Stars -> TON via Fragment (min 1,000 Stars, ~21 day hold) to the owner's TON wallet.
- Free teaser: optional channel (`TG_FREE_CHANNEL`) gets alerts after a 60 min delay plus the digest.
- Env: `TELEGRAM_BOT_TOKEN` (required), `TG_FREE_CHANNEL`, `TG_ADMIN_ID` (payment pings, `/stats`), `TG_PRICE_STARS`, `TG_TRIAL_DAYS`, `TG_FREE_DELAY_MIN`.
- From outside: `/health` of the pay server shows `telegram_bot` (running, name, inline on or off, groups, checks; no ids). The bot writes it
  to `status.json`. `error: conflict` means a second program reads the same bot token. `/check` links the bot while it runs.
- State: `telegram-bot/state.json`, `payments.jsonl`, `bot.log` next to pay_tick.py. Stores only Telegram ids and expiry.
- Data alerts only, no advice wording. Park rule: no paying subscriber 8 weeks after go-live (stop the task env var).
- Launch test: 10 groups or 100 checks by others within 4 weeks of going live; otherwise no more building for chat users.
- Tests: `python3 -m unittest telegram-bot/tests/test_tg_bot.py` and `.../test_tg_check.py`
