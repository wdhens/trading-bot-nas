"""Free Dutch dynamic electricity price sensors (Agent Data Desk)."""
from __future__ import annotations

from datetime import timedelta
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import DOMAIN, MCP_URL, SCAN_INTERVAL_MIN

_LOGGER = logging.getLogger(__name__)
PLATFORMS = ["sensor", "binary_sensor"]
BODY = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": "nl_energy_cheapest_hours", "arguments": {}}}


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    session = async_get_clientsession(hass)

    async def _fetch():
        try:
            async with session.post(
                MCP_URL, json=BODY, timeout=20,
                headers={"accept": "application/json, text/event-stream"},
            ) as resp:
                resp.raise_for_status()
                payload = await resp.json(content_type=None)
            data = payload["result"]["structuredContent"]
            if "now" not in data:
                raise ValueError("unexpected answer")
            return data
        except Exception as err:  # noqa: BLE001
            raise UpdateFailed(f"Agent Data Desk price feed: {err}") from err

    coordinator = DataUpdateCoordinator(
        hass, _LOGGER, name=DOMAIN, update_method=_fetch,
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
