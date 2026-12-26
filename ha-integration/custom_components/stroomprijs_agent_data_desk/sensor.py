from homeassistant.components.sensor import SensorEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import DOMAIN


async def async_setup_entry(hass, entry, async_add_entities):
    c = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([PriceNow(c, False), PriceNow(c, True), WindowStart(c)])


class _Base(CoordinatorEntity, SensorEntity):
    _attr_has_entity_name = True

    def __init__(self, coordinator, key, name):
        super().__init__(coordinator)
        self._attr_unique_id = f"{DOMAIN}_{key}"
        self._attr_name = name

    @property
    def attribution(self):
        return f"Data: {self.coordinator.data.get('source')}"


class PriceNow(_Base):
    _attr_native_unit_of_measurement = "EUR/kWh"
    _attr_suggested_display_precision = 4

    def __init__(self, coordinator, vat):
        super().__init__(coordinator, "price_incl_vat" if vat else "price_excl_vat",
                         "Prijs nu incl. btw" if vat else "Prijs nu excl. btw")
        self._vat = vat

    @property
    def native_value(self):
        n = self.coordinator.data["now"]
        return n["eur_kwh_incl_vat"] if self._vat else n["eur_kwh"]

    @property
    def extra_state_attributes(self):
        return {"vs_today": self.coordinator.data["now"].get("vs_today")}


class WindowStart(_Base):
    _attr_device_class = "timestamp"

    def __init__(self, coordinator):
        super().__init__(coordinator, "cheapest_window_start", "Start goedkoopste 3 uur")

    @property
    def native_value(self):
        w = self.coordinator.data.get("cheapest_3h_window") or {}
        s = w.get("start_utc")  # e.g. 2026-12-18T20:00Z
        return dt_util.parse_datetime(s.replace("Z", "+00:00")) if s else None

    @property
    def extra_state_attributes(self):
        w = self.coordinator.data.get("cheapest_3h_window") or {}
        return {"gemiddeld_eur_kwh_excl_btw": w.get("avg_eur_kwh"), "einde": w.get("end_local")}
