"""Devices, and entities that every camera has."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN

if TYPE_CHECKING:
    from .coordinator import RevealCoordinator


def hub_device_info(entry_id: str) -> DeviceInfo:
    """Device of the Reveal account."""
    return DeviceInfo(
        identifiers={(DOMAIN, entry_id)},
        name="Tactacam Reveal",
        manufacturer="Tactacam",
        model="Reveal account",
    )


def camera_device_info(coordinator: RevealCoordinator, camera_id: str) -> DeviceInfo:
    """Device of one Reveal camera.

    Complete in every platform: whichever is set up first names the device,
    and with it the entity IDs.
    """
    camera = coordinator.data[camera_id]["camera"]
    return DeviceInfo(
        identifiers={(DOMAIN, camera_id)},
        name=camera.get("name") or f"Reveal {camera_id[-4:]}",
        manufacturer="Tactacam",
        model=camera.get("model") or "Reveal",
    )


def async_add_per_camera(
    coordinator: RevealCoordinator,
    async_add_entities: AddConfigEntryEntitiesCallback,
    create: Callable[[str], Iterable[Entity]],
) -> None:
    """Add entities for every camera, also for one that joins the account later."""
    known: set[str] = set()

    @callback
    def add_new() -> None:
        if new := sorted(set(coordinator.data) - known):
            known.update(new)
            async_add_entities([entity for camera_id in new for entity in create(camera_id)])

    add_new()
    coordinator.entry.async_on_unload(coordinator.async_add_listener(add_new))
