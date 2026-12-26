"""Dutch day-ahead prices for this Home Assistant only: which source to ask, when, and the cheapest hours. No Home Assistant imports."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

ENERGY_CHARTS = "https://api.energy-charts.info/price?bzn=NL"
SMARD_INDEX = "https://www.smard.de/app/chart_data/256/DE/index_hour.json"
SMARD_WEEK = "https://www.smard.de/app/chart_data/256/DE/256_DE_hour_{}.json"
RETRY = timedelta(minutes=30)
HOUR = 3600


def from_energy_charts(raw: dict) -> dict[int, float]:
    """15-minute or hourly EUR/MWh -> {start of the hour (unix): EUR/kWh}."""
    hours: dict[int, list[float]] = {}
    for t, p in zip(raw.get("unix_seconds") or [], raw.get("price") or []):
        if p is not None:
            hours.setdefault(int(t) - int(t) % HOUR, []).append(float(p))
    return {h: round(sum(v) / len(v) / 1000, 5) for h, v in hours.items()}


def from_smard(raw: dict) -> dict[int, float]:
    return {int(t) // 1000: round(float(p) / 1000, 5) for t, p in raw.get("series") or [] if p is not None}


async def fetch(get_json, now: datetime) -> tuple[dict[int, float], str]:
    """Energy-Charts first, SMARD when it does not cover the present. `get_json` is an async function: URL -> parsed JSON."""
    errors = []
    try:
        hours = from_energy_charts(await get_json(ENERGY_CHARTS))
        if covers(hours, now):
            return hours, "Energy-Charts (Fraunhofer ISE)"
        errors.append("Energy-Charts: no price for this hour")
    except Exception as err:  # noqa: BLE001
        errors.append(f"Energy-Charts: {err!r}")
    try:
        weeks = sorted((await get_json(SMARD_INDEX))["timestamps"])[-2:]  # two, because a new week starts on Monday
        hours = {}
        for week in weeks:
            hours.update(from_smard(await get_json(SMARD_WEEK.format(week))))
        if covers(hours, now):
            return hours, "Bundesnetzagentur | SMARD.de"
        errors.append("SMARD: no price for this hour")
    except Exception as err:  # noqa: BLE001
        errors.append(f"SMARD: {err!r}")
    raise RuntimeError("; ".join(errors))


def covers(hours: dict[int, float], now: datetime) -> bool:
    t = int(now.timestamp())
    return t - t % HOUR in hours


def should_fetch(hours: dict[int, float], last_try: datetime | None, now: datetime) -> bool:
    """`now` in Dutch time. Ask only when this hour is missing, or tomorrow is missing after 13:15, and at most every half hour."""
    if last_try and now - last_try < RETRY:
        return False
    if not covers(hours, now):
        return True
    published = now.hour * 60 + now.minute >= 13 * 60 + 15
    tomorrow_noon = (now + timedelta(days=1)).replace(hour=12, minute=0, second=0, microsecond=0)
    return published and not covers(hours, tomorrow_noon)


def cheapest_3h(hours: dict[int, float], day, tz) -> dict | None:
    """Cheapest three hours in a row that start on `day` (Dutch date)."""
    best = None
    for h in sorted(hours):
        run = [hours.get(h + i * HOUR) for i in range(3)]
        if None in run or datetime.fromtimestamp(h, tz).date() != day:
            continue
        avg = round(sum(run) / 3, 5)
        if best is None or avg < best["avg_eur_kwh"]:
            end = h + 3 * HOUR
            best = {"hours": 3, "start_utc": datetime.fromtimestamp(h, timezone.utc).strftime("%Y-%m-%dT%H:%MZ"),
                    "end_local": datetime.fromtimestamp(end, tz).strftime("%Y-%m-%d %H:%M"), "avg_eur_kwh": avg, "end": end}
    return best


def summary(hours: dict[int, float], now: datetime) -> dict:
    """The values behind the sensors. `now` in Dutch time."""
    t = int(now.timestamp())
    cur = hours[t - t % HOUR]
    today = [p for h, p in hours.items() if datetime.fromtimestamp(h, now.tzinfo).date() == now.date()]
    low, high = min(today), max(today)
    level = None
    if high > low:
        pos = (cur - low) / (high - low)
        level = "cheap" if pos < 0.33 else "expensive" if pos > 0.67 else "normal"
    best = None
    for day in (now.date(), now.date() + timedelta(days=1)):  # one fixed window a day, so it does not shift while it is running
        best = cheapest_3h(hours, day, now.tzinfo)
        if best and best["end"] > t:
            break
        best = None
    if best:
        best.pop("end")
    return {"now": {"eur_kwh": cur, "eur_kwh_incl_vat": round(cur * 1.21, 5), "vs_today": level}, "cheapest_3h_window": best}
