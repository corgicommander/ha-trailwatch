"""Review screen: pick the label for the photo being reviewed."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import RevealConfigEntry, RevealCoordinator
from .entity import hub_device_info

CHOOSE = "Choose…"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: RevealConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the label list."""
    async_add_entities([ReviewLabelSelect(entry.runtime_data)])


class ReviewLabelSelect(SelectEntity):
    """Choosing a label sorts the photo and moves on to the next one."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_name = "Review sort as"
    _attr_translation_key = "review_sort_as"
    _attr_icon = "mdi:tag-arrow-right-outline"
    _attr_current_option = CHOOSE

    def __init__(self, coordinator: RevealCoordinator) -> None:
        self._coordinator = coordinator
        entry_id = coordinator.entry.entry_id
        self._attr_unique_id = f"{entry_id}_review_sort_as"
        self._attr_device_info = hub_device_info(entry_id)

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self._coordinator.review.async_add_listener(self._updated))

    @callback
    def _updated(self) -> None:
        self.async_write_ha_state()

    @property
    def options(self) -> list[str]:
        return [CHOOSE, *self._coordinator.review.labels]

    async def async_select_option(self, option: str) -> None:
        if option == CHOOSE:
            return
        try:
            await self._coordinator.review.async_sort(option)
        except (ValueError, FileNotFoundError) as err:
            raise HomeAssistantError(str(err)) from err
