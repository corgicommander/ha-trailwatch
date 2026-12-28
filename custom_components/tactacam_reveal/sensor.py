"""Sensors of the cameras, the classification and the review queue."""

from __future__ import annotations

from datetime import datetime
from typing import Any, ClassVar

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .archive import camera_of, capture_time, captured_text
from .const import CONF_AI_COST_PER_CALL, DEFAULT_AI_COST_PER_CALL, DOMAIN
from .coordinator import RevealConfigEntry, RevealCoordinator
from .entity import async_add_per_camera, camera_device_info, hub_device_info
from .labels import pretty_category
from .local_model import ModelState


async def async_setup_entry(
    hass: HomeAssistant,
    entry: RevealConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the sensors."""
    coordinator = entry.runtime_data
    hub: list[SensorEntity] = [
        ProcessingSensor(coordinator),
        ReviewQueueSensor(coordinator),
        ReviewDetailsSensor(coordinator),
        VideoRequestsSensor(coordinator),
        *(UsageSensor(coordinator, kind) for kind in UsageSensor.KINDS),
    ]
    if coordinator.model:
        hub.append(BuiltInModelSensor(coordinator))
    else:  # Another classifier was chosen since.
        entities = er.async_get(hass)
        unique_id = f"{entry.entry_id}_{BuiltInModelSensor.key}"
        if entity_id := entities.async_get_entity_id("sensor", DOMAIN, unique_id):
            entities.async_remove(entity_id)
    async_add_entities(hub)
    async_add_per_camera(
        coordinator,
        async_add_entities,
        lambda camera_id: [
            RevealBatterySensor(coordinator, camera_id),
            RevealSignalSensor(coordinator, camera_id),
            LastSightingSensor(coordinator, camera_id),
            SightingsTodaySensor(coordinator, camera_id),
        ],
    )


# ----------------------------------------------------------------- per camera


class RevealStatusSensor(CoordinatorEntity[RevealCoordinator], SensorEntity):
    """A value that the camera itself reports."""

    _attr_has_entity_name = True
    _attr_state_class = SensorStateClass.MEASUREMENT
    _key: str

    def __init__(self, coordinator: RevealCoordinator, camera_id: str) -> None:
        super().__init__(coordinator)
        self._camera_id = camera_id
        self._attr_unique_id = f"tactacam_reveal_{camera_id}_{self._key}"
        self._attr_device_info = camera_device_info(coordinator, camera_id)

    @property
    def available(self) -> bool:
        return super().available and self._camera_id in self.coordinator.data

    @property
    def native_value(self) -> Any:
        camera = self.coordinator.data.get(self._camera_id, {}).get("camera", {})
        return (camera.get("status") or {}).get(self._key)


class RevealBatterySensor(RevealStatusSensor):
    """Battery level; Home Assistant picks an icon that matches it."""

    _key = "batteryLevel"
    _attr_name = "Battery"
    _attr_device_class = SensorDeviceClass.BATTERY
    _attr_native_unit_of_measurement = PERCENTAGE


class RevealSignalSensor(RevealStatusSensor):
    """Cell signal in bars."""

    _key = "signal"
    _attr_name = "Signal"
    _attr_native_unit_of_measurement = "bars"

    @property
    def icon(self) -> str:
        bars = self.native_value
        if not isinstance(bars, (int, float)) or bars <= 0:
            return "mdi:signal-cellular-outline"
        return f"mdi:signal-cellular-{min(int(bars), 3)}"


class _StatsSensor(SensorEntity):
    """Sensor fed by the persisted statistics."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, coordinator: RevealCoordinator) -> None:
        self._coordinator = coordinator

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self._coordinator.stats.async_add_listener(self._updated))

    @callback
    def _updated(self) -> None:
        self.async_write_ha_state()


class LastSightingSensor(_StatsSensor):
    """What a camera saw most recently (empty frames excluded)."""

    _attr_name = "Last sighting"
    _attr_icon = "mdi:paw"

    def __init__(self, coordinator: RevealCoordinator, camera_id: str) -> None:
        super().__init__(coordinator)
        self._folder = coordinator.folders[camera_id]
        self._attr_unique_id = f"tactacam_reveal_{camera_id}_last_sighting"
        self._attr_device_info = camera_device_info(coordinator, camera_id)

    @property
    def _last(self) -> dict[str, Any]:
        return self._coordinator.stats.camera(self._folder).get("last") or {}

    @property
    def native_value(self) -> str | None:
        return pretty_category(self._last["category"]) if self._last else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        last = self._last
        return {
            "subject": last.get("subject"),
            "reason": last.get("reason"),
            "decided_by": last.get("source"),
            "seen_at": last.get("time"),
            "labels": last.get("labels"),
        }


class SightingsTodaySensor(_StatsSensor):
    """Photos with something in them so far today, with a count per animal."""

    _attr_name = "Sightings today"
    _attr_icon = "mdi:counter"
    _attr_state_class = SensorStateClass.TOTAL
    _attr_native_unit_of_measurement = "sightings"

    def __init__(self, coordinator: RevealCoordinator, camera_id: str) -> None:
        super().__init__(coordinator)
        self._folder = coordinator.folders[camera_id]
        self._attr_unique_id = f"tactacam_reveal_{camera_id}_sightings_today"
        self._attr_device_info = camera_device_info(coordinator, camera_id)

    @property
    def native_value(self) -> int:
        return self._coordinator.stats.sightings_today(self._folder)

    @property
    def last_reset(self) -> datetime:
        return dt_util.start_of_local_day()

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return dict(self._coordinator.stats.camera(self._folder)["today"]["counts"])


# ----------------------------------------------------------------- the account


class UsageSensor(_StatsSensor):
    """Local versus cloud classification this month, and what that saved."""

    KINDS = ("local", "cloud_calls", "local_share", "savings", "cloud_cost")
    _NAMES: ClassVar[dict[str, tuple[str, str]]] = {
        "local": ("Local classifications this month", "mdi:desktop-classic"),
        "cloud_calls": ("Cloud AI calls this month", "mdi:cloud-outline"),
        "local_share": ("Local share this month", "mdi:chart-donut"),
        "savings": ("Estimated AI savings this month", "mdi:piggy-bank-outline"),
        "cloud_cost": ("Estimated AI cost this month", "mdi:cash"),
    }

    def __init__(self, coordinator: RevealCoordinator, kind: str) -> None:
        super().__init__(coordinator)
        self._kind = kind
        self._attr_name, self._attr_icon = self._NAMES[kind]
        entry_id = coordinator.entry.entry_id
        self._attr_unique_id = f"{entry_id}_usage_{kind}"
        self._attr_device_info = hub_device_info(entry_id)
        self._cost = float(coordinator.options.get(CONF_AI_COST_PER_CALL, DEFAULT_AI_COST_PER_CALL))
        self._attr_state_class = SensorStateClass.TOTAL
        if kind in ("savings", "cloud_cost"):
            self._attr_device_class = SensorDeviceClass.MONETARY
            self._attr_native_unit_of_measurement = "USD"
            self._attr_suggested_display_precision = 2
        elif kind == "local_share":
            self._attr_state_class = SensorStateClass.MEASUREMENT
            self._attr_native_unit_of_measurement = PERCENTAGE
            self._attr_suggested_display_precision = 0
        else:
            self._attr_native_unit_of_measurement = "photos" if kind == "local" else "calls"

    @property
    def last_reset(self) -> datetime | None:
        if self._attr_state_class is not SensorStateClass.TOTAL:
            return None
        return dt_util.start_of_local_day(dt_util.now().replace(day=1))

    @property
    def native_value(self) -> float | None:
        usage = self._coordinator.stats.usage
        local, ai = usage["local_month"], usage["ai_month"]
        if self._kind == "local":
            return local
        if self._kind == "cloud_calls":
            return usage["ai_calls_month"]
        if self._kind == "local_share":
            return round(100 * local / (local + ai), 1) if local + ai else None
        if self._kind == "savings":
            # Every photo settled locally is a cloud call that was not needed.
            return round(local * self._cost, 2)
        return round(usage["ai_calls_month"] * self._cost, 2)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        usage = self._coordinator.stats.usage
        return {
            "today_local": usage["local_day"],
            "today_cloud_photos": usage["ai_day"],
            "today_cloud_calls": usage["ai_calls_day"],
            "month_cloud_photos": usage["ai_month"],
            "month_unsorted": usage["unsorted_month"],
            "cost_per_cloud_call": self._cost,
            "month": usage.get("month"),
        }


class _HubSensor(SensorEntity):
    """A sensor of the account that is told when it has something new."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    key: str

    def __init__(self, coordinator: RevealCoordinator) -> None:
        self._coordinator = coordinator
        entry_id = coordinator.entry.entry_id
        self._attr_unique_id = f"{entry_id}_{self.key}"
        self._attr_device_info = hub_device_info(entry_id)

    @property
    def _sources(self) -> tuple[Any, ...]:
        raise NotImplementedError

    async def async_added_to_hass(self) -> None:
        for source in self._sources:
            self.async_on_remove(source.async_add_listener(self._updated))

    @callback
    def _updated(self) -> None:
        self.async_write_ha_state()


class ProcessingSensor(_HubSensor):
    """Progress of a running archive classification, or idle."""

    key = "processing"
    _attr_name = "Photo processing"
    # The gallery page finds it by this.
    _attr_translation_key = "photo_processing"
    _unrecorded_attributes = frozenset({"processed", "older_photos"})
    _attr_icon = "mdi:progress-clock"

    @property
    def _sources(self) -> tuple[Any, ...]:
        return self._coordinator.sorter, self._coordinator.videos

    @property
    def native_value(self) -> str:
        sorter = self._coordinator.sorter
        if not sorter.batch_running:
            return "idle"
        return f"{sorter.batch_done}/{sorter.batch_total}"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        sorter = self._coordinator.sorter
        return {
            "processed": sorter.batch_done,
            "total": sorter.batch_total,
            # New arrivals that could not be classified yet and are tried again.
            "waiting_photos": len(sorter.waiting),
            "waiting_videos": len(self._coordinator.videos.waiting),
            # Found so far, while older photos are being fetched.
            "older_photos": self._coordinator.older_found,
        }


class BuiltInModelSensor(_HubSensor):
    """What the built-in wildlife model is doing."""

    key = "built_in_model"
    _attr_name = "Built-in model"
    _attr_translation_key = "built_in_model"
    _attr_icon = "mdi:brain"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options: ClassVar[list[str]] = [state.value for state in ModelState]
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def _sources(self) -> tuple[Any, ...]:
        return (self._coordinator.model,)

    @property
    def native_value(self) -> str:
        return self._coordinator.model.state.value

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        model = self._coordinator.model
        return {
            "download_progress": model.progress,
            "problem": model.error,
            "seconds_per_photo": model.seconds_per_photo,
        }


class ReviewQueueSensor(_HubSensor):
    """Photos the classifiers were unsure about, waiting for a person."""

    key = "review_queue"
    _attr_name = "Photos to review"
    _attr_translation_key = "photos_to_review"
    _attr_icon = "mdi:image-search-outline"
    _attr_native_unit_of_measurement = "photos"

    @property
    def _sources(self) -> tuple[Any, ...]:
        return (self._coordinator.review,)

    @property
    def native_value(self) -> int:
        return len(self._coordinator.review.items)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            self._coordinator.camera_title(camera): count
            for camera, count in self._coordinator.review.counts.items()
        }


class ReviewDetailsSensor(_HubSensor):
    """Position in the review queue, with what the classifier thought."""

    key = "review_details"
    _attr_name = "Review details"
    # Translation keys let the review card find its entities.
    _attr_translation_key = "review_details"
    _attr_icon = "mdi:image-search"
    # Only the review card needs these; they would fill the history.
    _unrecorded_attributes = frozenset(
        {"labels", "media_content_id", "last_sorted", "reason", "camera_folder", "can_ask_ai"}
    )

    @property
    def _sources(self) -> tuple[Any, ...]:
        return (self._coordinator.review,)

    @property
    def native_value(self) -> str:
        review = self._coordinator.review
        if not review.items:
            return "Nothing to review"
        return f"{review.index + 1} of {len(review.items)}"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        review = self._coordinator.review
        relative = review.current
        note = review.note(relative)
        name = relative.rsplit("/", 1)[-1] if relative else None
        last = review.last or {}
        return {
            "camera": self._coordinator.camera_title(camera_of(relative)) if relative else None,
            "camera_folder": camera_of(relative) if relative else None,
            "file": name,
            "captured": captured_text(name),
            "taken": taken.isoformat() if (taken := capture_time(name or "")) else None,
            "has_video": relative in review.videos,
            "guess": note.get("subject"),
            "reason": note.get("reason"),
            "decided_by": note.get("source"),
            "asking_ai": relative is not None and review.asking == relative,
            "can_ask_ai": self._coordinator.classifier.has_ai,
            "media_content_id": self._coordinator.media_id(relative) if relative else None,
            "labels": review.labels,
            "last_sorted": (
                {key: last[key] for key in ("file", "title", "by")}
                | {"camera_folder": camera_of(last["path"])}
                if last
                else None
            ),
        }


class VideoRequestsSensor(_HubSensor):
    """Video requests: queued, outstanding and the last outcome."""

    key = "video_requests"
    _attr_name = "Video requests"
    _attr_translation_key = "video_requests"
    _attr_icon = "mdi:video-wireless-outline"
    _attr_native_unit_of_measurement = "videos"

    @property
    def _sources(self) -> tuple[Any, ...]:
        return (self._coordinator.videos,)

    @property
    def native_value(self) -> int:
        videos = self._coordinator.videos
        return len(videos.queue) + (1 if videos.pending else 0)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        videos = self._coordinator.videos
        pending = videos.pending or {}
        return {
            "automatic_requests": videos.auto_request,
            "waiting_for": pending.get("relative", "").rsplit("/", 1)[-1] or None,
            "requested_at": pending.get("requested_iso"),
            "queued": [item["relative"].rsplit("/", 1)[-1] for item in videos.queue],
            "last_result": videos.last_result,
        }
