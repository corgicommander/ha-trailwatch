"""How far back "Process recent photos" goes."""

from __future__ import annotations

from homeassistant.components.number import NumberMode, RestoreNumber
from homeassistant.const import EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DEFAULT_BACKLOG_DAYS
from .coordinator import RevealConfigEntry, RevealCoordinator
from .entity import hub_device_info


async def async_setup_entry(
    hass: HomeAssistant,
    entry: RevealConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the number."""
    async_add_entities([BacklogDaysNumber(entry.runtime_data)])


class BacklogDaysNumber(RestoreNumber):
    """How many days back the "Process recent photos" button reaches."""

    _attr_has_entity_name = True
    _attr_name = "Days to process"
    _attr_icon = "mdi:calendar-range"
    # Grouped with the processing buttons and classifier status on the device page.
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_mode = NumberMode.BOX
    _attr_native_min_value = 1
    _attr_native_max_value = 3650
    _attr_native_step = 1
    _attr_native_unit_of_measurement = UnitOfTime.DAYS

    def __init__(self, coordinator: RevealCoordinator) -> None:
        self._coordinator = coordinator
        entry_id = coordinator.entry.entry_id
        self._attr_unique_id = f"{entry_id}_backlog_days"
        self._attr_device_info = hub_device_info(entry_id)
        self._attr_native_value = DEFAULT_BACKLOG_DAYS

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_number_data()
        if last is not None and last.native_value is not None:
            self._attr_native_value = last.native_value
        self._coordinator.backlog_days = int(self._attr_native_value)

    async def async_set_native_value(self, value: float) -> None:
        self._attr_native_value = value
        self._coordinator.backlog_days = int(value)
        self.async_write_ha_state()
