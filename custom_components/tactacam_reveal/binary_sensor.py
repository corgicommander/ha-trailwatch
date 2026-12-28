"""Whether the local classifier can be used right now."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import RevealConfigEntry, RevealCoordinator
from .entity import hub_device_info


async def async_setup_entry(
    hass: HomeAssistant,
    entry: RevealConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the status of the classifier."""
    async_add_entities([ClassifierOnlineSensor(entry.runtime_data)])


class ClassifierOnlineSensor(BinarySensorEntity):
    """On while the built-in model or the classifier server is usable."""

    _attr_has_entity_name = True
    _attr_name = "Classifier online"
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_should_poll = False

    def __init__(self, coordinator: RevealCoordinator) -> None:
        self._health = coordinator.health
        self._model = coordinator.model
        entry_id = coordinator.entry.entry_id
        self._attr_unique_id = f"{entry_id}_classifier_online"
        self._attr_device_info = hub_device_info(entry_id)

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self._health.async_add_listener(self._updated))
        if self._model:
            self.async_on_remove(self._model.async_add_listener(self._updated))

    @callback
    def _updated(self) -> None:
        self.async_write_ha_state()

    @property
    def available(self) -> bool:
        # Without a local classifier there is nothing to report.
        return self._health.enabled or self._model is not None

    @property
    def is_on(self) -> bool | None:
        return self._model.ready if self._model else self._health.online

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "url": self._health.url or None,
            "server_version": self._health.version,
            "ai_fallback_error": self._health.ai_error,
        }
