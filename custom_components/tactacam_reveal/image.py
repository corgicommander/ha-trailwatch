"""Per-camera image of the most recent real sighting, and the photo in review."""

from __future__ import annotations

from datetime import datetime

from homeassistant.components.image import ImageEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .archive import archive_location, locate_media
from .coordinator import RevealConfigEntry, RevealCoordinator
from .entity import async_add_per_camera, camera_device_info, hub_device_info


async def async_setup_entry(
    hass: HomeAssistant,
    entry: RevealConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the image entities."""
    coordinator = entry.runtime_data
    async_add_entities([ReviewImage(hass, coordinator)])
    async_add_per_camera(
        coordinator,
        async_add_entities,
        lambda camera_id: [LastSightingImage(hass, coordinator, camera_id)],
    )


class _ArchivedImage(ImageEntity):
    """An image from the archive."""

    _attr_has_entity_name = True
    _attr_content_type = "image/jpeg"

    def __init__(self, hass: HomeAssistant, coordinator: RevealCoordinator) -> None:
        super().__init__(hass)
        self._coordinator = coordinator
        self._relative: str | None = None

    def _sync(self) -> bool:
        """Take over what to show. Returns whether it changed."""
        raise NotImplementedError

    @callback
    def _updated(self) -> None:
        if self._sync():
            self.async_write_ha_state()

    async def async_image(self) -> bytes | None:
        """The file, wherever it has been sorted to."""
        if not self._relative:
            return None
        _, root = archive_location(self.hass)
        path = await self.hass.async_add_executor_job(locate_media, root, self._relative)
        return await self.hass.async_add_executor_job(path.read_bytes) if path else None


class LastSightingImage(_ArchivedImage):
    """The archived photo of a camera's last sighting (not its last trigger)."""

    _attr_name = "Last sighting photo"

    def __init__(self, hass: HomeAssistant, coordinator: RevealCoordinator, camera_id: str) -> None:
        super().__init__(hass, coordinator)
        self._folder = coordinator.folders[camera_id]
        self._attr_unique_id = f"tactacam_reveal_{camera_id}_last_sighting_image"
        self._attr_device_info = camera_device_info(coordinator, camera_id)
        self._sync()

    def _sync(self) -> bool:
        last = self._coordinator.stats.camera(self._folder).get("last") or {}
        if last.get("relative") == self._relative:
            return False
        self._relative = last.get("relative")
        seen = dt_util.parse_datetime(last["time"]) if last.get("time") else None
        self._attr_image_last_updated = seen or datetime.min.replace(tzinfo=dt_util.UTC)
        return True

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self._coordinator.stats.async_add_listener(self._updated))


class ReviewImage(_ArchivedImage):
    """The photo currently shown on the review screen."""

    _attr_name = "Review photo"
    _attr_translation_key = "review_photo"

    def __init__(self, hass: HomeAssistant, coordinator: RevealCoordinator) -> None:
        super().__init__(hass, coordinator)
        entry_id = coordinator.entry.entry_id
        self._attr_unique_id = f"{entry_id}_review_photo"
        self._attr_device_info = hub_device_info(entry_id)
        self._sync()

    def _sync(self) -> bool:
        current = self._coordinator.review.current
        if current == self._relative and self._attr_image_last_updated is not None:
            return False
        self._relative = current
        # A new timestamp makes the frontend fetch the new picture.
        self._attr_image_last_updated = dt_util.utcnow()
        return True

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self._coordinator.review.async_add_listener(self._updated))
