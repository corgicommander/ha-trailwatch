"""Buttons to sort the archive and to work through the review queue."""

from __future__ import annotations

from datetime import timedelta
from typing import ClassVar

from homeassistant.components.button import ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .coordinator import RevealConfigEntry, RevealCoordinator
from .entity import hub_device_info
from .labels import FALSE_POSITIVES, REFERENCE


async def async_setup_entry(
    hass: HomeAssistant,
    entry: RevealConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the buttons."""
    coordinator = entry.runtime_data
    async_add_entities(
        [
            ProcessPhotosButton(coordinator, recent=True),
            ProcessPhotosButton(coordinator, recent=False),
            StopProcessingButton(coordinator),
            FetchOlderButton(coordinator),
            *(ReviewButton(coordinator, action) for action in ReviewButton.ACTIONS),
        ]
    )


class _HubButton(ButtonEntity):
    """A button of the account's device."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: RevealCoordinator, key: str) -> None:
        self._coordinator = coordinator
        entry_id = coordinator.entry.entry_id
        self._attr_unique_id = f"{entry_id}_{key}"
        self._attr_device_info = hub_device_info(entry_id)


class ProcessPhotosButton(_HubButton):
    """Classify and sort archived photos that have not been sorted yet."""

    # Shown together with "Classifier online" and "Days to process"; the device
    # page sorts each section by name, so "recent" lists before "whole".
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: RevealCoordinator, *, recent: bool) -> None:
        key = "process_recent" if recent else "process_backlog"
        super().__init__(coordinator, key)
        self._attr_translation_key = key  # The gallery page finds it by this.
        self._recent = recent
        self._attr_name = "Process recent photos" if recent else "Process whole backlog"
        self._attr_icon = "mdi:image-search" if recent else "mdi:image-multiple"

    async def async_press(self) -> None:
        """Start a run in the background."""
        if not self._coordinator.classifier.enabled:
            raise HomeAssistantError(
                "Turn on the built-in model, or set a classifier server or an AI Task entity,"
                " in the integration's options"
            )
        since = None
        if self._recent:
            days = self._coordinator.backlog_days
            since = (dt_util.now().date() - timedelta(days=days)).isoformat()
        try:
            await self._coordinator.sorter.async_sort_archive(None, since, None, False)
        except RuntimeError as err:
            raise HomeAssistantError(str(err)) from err


class StopProcessingButton(_HubButton):
    """Stop such a run; what is sorted stays sorted."""

    _attr_name = "Stop processing"
    _attr_translation_key = "process_stop"
    _attr_icon = "mdi:stop-circle-outline"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: RevealCoordinator) -> None:
        super().__init__(coordinator, "process_stop")

    async def async_press(self) -> None:
        """Stop."""
        self._coordinator.sorter.async_cancel_batch()


class FetchOlderButton(_HubButton):
    """Archive what Reveal still has from before the first sync, too."""

    _attr_name = "Fetch older photos"
    _attr_translation_key = "fetch_older"
    _attr_icon = "mdi:history"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: RevealCoordinator) -> None:
        super().__init__(coordinator, "fetch_older")

    async def async_press(self) -> None:
        """Look through everything that Reveal lists."""
        try:
            self._coordinator.async_fetch_older()
        except ValueError as err:
            raise HomeAssistantError(str(err)) from err


class ReviewButton(_HubButton):
    """Review screen actions for the photo being reviewed."""

    # action: (name, icon)
    ACTIONS: ClassVar[dict[str, tuple[str, str]]] = {
        "previous": ("Review previous", "mdi:chevron-left"),
        "next": ("Review skip", "mdi:chevron-right"),
        "empty": ("Review empty", "mdi:image-off-outline"),
        "reference": ("Review use as reference", "mdi:image-filter-center-focus"),
        "ask_ai": ("Review ask AI", "mdi:robot-outline"),
    }

    def __init__(self, coordinator: RevealCoordinator, action: str) -> None:
        super().__init__(coordinator, f"review_{action}")
        self._action = action
        self._attr_name, self._attr_icon = self.ACTIONS[action]
        self._attr_translation_key = f"review_{action}"

    async def async_press(self) -> None:
        """Act on the photo that is on the review screen."""
        review = self._coordinator.review
        try:
            if self._action == "previous":
                review.step(-1)
            elif self._action == "next":
                review.step(1)
            elif self._action == "empty":
                await review.async_sort(FALSE_POSITIVES)
            elif self._action == "reference":
                await review.async_sort(REFERENCE)
            else:
                await review.async_ask_ai()
        except (ValueError, FileNotFoundError) as err:
            raise HomeAssistantError(str(err)) from err
        except HomeAssistantError:
            raise
        except Exception as err:  # AI provider errors: show them, don't crash.
            raise HomeAssistantError(f"The AI request failed: {err}") from err
