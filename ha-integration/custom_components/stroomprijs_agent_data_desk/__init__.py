"""Dutch dynamic electricity price sensors. This Home Assistant asks the public sources itself."""
from __future__ import annotations

from datetime import timedelta
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import DOMAIN, SCAN_INTERVAL_MIN
from .prices import covers, fetch, should_fetch, summary

_LOGGER = logging.getLogger(__name__)
PLATFORMS = ["sensor", "binary_sensor"]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    session = async_get_clientsession(hass)
    amsterdam = await dt_util.async_get_time_zone("Europe/Amsterdam")
    state = {"hours": {}, "source": None, "last_try": None}

    async def _get_json(url):
        async with session.get(url, timeout=20, headers={"accept": "application/json"}) as resp:
            resp.raise_for_status()
            return await resp.json(content_type=None)

    async def _update():
        now = dt_util.now(amsterdam)
        error = "no price for this hour yet"
        if should_fetch(state["hours"], state["last_try"], now):
            state["last_try"] = now
            try:
                state["hours"], state["source"] = await fetch(_get_json, now)
            except Exception as err:  # noqa: BLE001 - prices we already have stay valid
                error = str(err)
        if not covers(state["hours"], now):
            raise UpdateFailed(f"Stroomprijs NL: {error}")
        return {**summary(state["hours"], now), "source": state["source"]}

    coordinator = DataUpdateCoordinator(
        hass, _LOGGER, name=DOMAIN, update_method=_update,
        update_interval=timedelta(minutes=SCAN_INTERVAL_MIN),
    )
    await coordinator.async_config_entry_first_refresh()
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if ok:
        hass.data[DOMAIN].pop(entry.entry_id, None)
    return ok
