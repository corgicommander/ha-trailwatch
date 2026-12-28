"""The newest photo of every camera."""

from __future__ import annotations

import asyncio
from typing import Any

from homeassistant.components.camera import Camera
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import RevealError
from .coordinator import RevealConfigEntry, RevealCoordinator
from .entity import async_add_per_camera, camera_device_info


async def async_setup_entry(
    hass: HomeAssistant,
    entry: RevealConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the camera entities."""
    coordinator = entry.runtime_data
    async_add_per_camera(
        coordinator, async_add_entities, lambda camera_id: [RevealCamera(coordinator, camera_id)]
    )


class RevealCamera(CoordinatorEntity[RevealCoordinator], Camera):
    """Shows the last photo a camera sent, whatever is in it."""

    _attr_has_entity_name = True
    # The camera is the device's main entity, so use the device name alone.
    _attr_name = None
    # The picture changes a few times a day, not twice a second.
    _attr_frame_interval = 10
    # Where a camera hangs is nobody's business, and history is kept for long.
    _unrecorded_attributes = frozenset({"location"})

    def __init__(self, coordinator: RevealCoordinator, camera_id: str) -> None:
        # CoordinatorEntity does not initialize Camera's provider fields in
        # Home Assistant 2026, so both base initializers are required.
        Camera.__init__(self)
        CoordinatorEntity.__init__(self, coordinator)
        self._camera_id = camera_id
        self._attr_unique_id = f"tactacam_reveal_{camera_id}"
        self._attr_device_info = camera_device_info(coordinator, camera_id)
        self._cached: tuple[Any, bytes] | None = None
        self._download = asyncio.Lock()

    @property
    def available(self) -> bool:
        return super().available and self._camera_id in self.coordinator.data

    async def async_camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        """The photo, downloaded once however often it is looked at."""
        photo = self.coordinator.data.get(self._camera_id, {}).get("photo")
        if not photo or not photo.get("photoUrl"):
            return None
        key = (photo.get("photoId"), photo.get("hdPhoto"))
        async with self._download:  # Several views at once share one download.
            if self._cached is None or self._cached[0] != key:
                try:
                    content = await self.coordinator.api.async_image(photo["photoUrl"])
                except RevealError:
                    return self._cached[1] if self._cached else None
                self._cached = key, content
            return self._cached[1]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        data = self.coordinator.data[self._camera_id]
        photo, camera = data.get("photo") or {}, data["camera"]
        status = camera.get("status") or {}
        return {
            "photo_id": photo.get("photoId"),
            "captured_at": photo.get("createdAt") or photo.get("dateCreated"),
            "location": camera.get("location"),
            "battery": status.get("batteryLevel"),
            "signal": status.get("signal"),
        }
