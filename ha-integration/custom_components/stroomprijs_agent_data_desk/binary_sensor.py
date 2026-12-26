from datetime import timedelta

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import DOMAIN


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([InWindow(hass.data[DOMAIN][entry.entry_id])])


class InWindow(CoordinatorEntity, BinarySensorEntity):
    """On while the cheapest 3-hour window of the published prices is running."""
    _attr_has_entity_name = True
    _attr_name = "Goedkoopste 3 uur actief"

    def __init__(self, coordinator):
        super().__init__(coordinator)
        self._attr_unique_id = f"{DOMAIN}_in_cheapest_window"

    @property
    def is_on(self):
        w = self.coordinator.data.get("cheapest_3h_window") or {}
        s = w.get("start_utc")
        if not s:
            return False
        start = dt_util.parse_datetime(s.replace("Z", "+00:00"))
        return start <= dt_util.utcnow() < start + timedelta(hours=w.get("hours", 3))
