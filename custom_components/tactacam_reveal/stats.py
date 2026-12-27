"""Persisted sighting and classifier-usage statistics."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import datetime
from typing import Any

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import DOMAIN

USAGE_KEYS = ("local", "ai", "ai_calls", "unsorted")


def _empty_usage() -> dict[str, Any]:
    return {f"{key}_{period}": 0 for key in USAGE_KEYS for period in ("day", "month")}


class TactacamStats:
    """Last sightings and daily counts per camera, plus local/cloud usage."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self.hass = hass
        self._store: Store[dict[str, Any]] = Store(hass, 1, f"{DOMAIN}.{entry_id}.stats")
        self.data: dict[str, Any] = {"cameras": {}, "usage": _empty_usage()}
        self._listeners: list[Callable[[], None]] = []

    async def async_load(self) -> None:
        """Read what was counted before."""
        if stored := await self._store.async_load():
            self.data = stored
            self.data.setdefault("cameras", {})
            self.data["usage"] = {**_empty_usage(), **self.data.get("usage", {})}
        self._roll()

    async def async_save(self) -> None:
        """Write now; a pending delayed save would come too late or overwrite."""
        await self._store.async_save(self.data)

    @callback
    def async_add_listener(self, listener: Callable[[], None]) -> CALLBACK_TYPE:
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    @callback
    def async_notify(self, _now: datetime | None = None) -> None:
        """Let the sensors read the counters again, for example at midnight."""
        for listener in list(self._listeners):
            listener()

    def _roll(self) -> None:
        """Reset daily and monthly counters when the date changes."""
        today = dt_util.now().date()
        usage = self.data["usage"]
        for period, current in (("day", today.isoformat()), ("month", today.strftime("%Y-%m"))):
            if usage.get(period) != current:
                usage.update({f"{key}_{period}": 0 for key in USAGE_KEYS})
                usage[period] = current
        for camera in self.data["cameras"].values():
            if (camera.get("today") or {}).get("date") != today.isoformat():
                camera["today"] = {"date": today.isoformat(), "photos": 0, "counts": {}}

    def camera(self, folder: str) -> dict[str, Any]:
        """Last sighting and today's counts of one camera."""
        self._roll()
        today = {"date": dt_util.now().date().isoformat(), "photos": 0, "counts": {}}
        return self.data["cameras"].setdefault(folder, {"last": None, "today": today})

    def sightings_today(self, folder: str) -> int:
        """Photos with something in them taken today."""
        today = self.camera(folder)["today"]
        # Counted since 1.1; before that only the labels were.
        return today.get("photos") or max(today["counts"].values(), default=0)

    @property
    def last_alerts(self) -> dict[str, str]:
        """When a phone was last told about an animal, by camera and label."""
        return self.data.setdefault("last_alerts", {})

    @property
    def usage(self) -> dict[str, Any]:
        self._roll()
        return self.data["usage"]

    @callback
    def async_count_ai_call(self) -> None:
        """Every answered AI request costs money, whatever became of it."""
        for period in ("day", "month"):
            self.usage[f"ai_calls_{period}"] += 1
        self._changed()

    @callback
    def async_record(
        self,
        folder: str,
        result: dict[str, Any],
        taken: datetime | None,
        *,
        new_labels: Iterable[str],
        first: bool = True,
        live: bool = True,
        decided: bool = True,
    ) -> None:
        """Count one classification.

        `taken` is the capture time (camera local time). `new_labels` are the
        animals not counted for this photo yet; `first` is False when the photo
        already was a sighting before its clip was looked at; `decided` is
        False when nobody could tell what is in it, which saves no AI call.
        """
        usage = self.usage
        source = result["source"] if decided else "unsorted"
        for period in ("day", "month"):
            usage[f"{source}_{period}"] += 1
        labels = list(new_labels)
        if live and labels:
            now = dt_util.now()
            taken = taken or now.replace(tzinfo=None)
            camera = self.camera(folder)
            last = camera["last"] or {}
            if taken.isoformat() >= (last.get("taken") or ""):
                camera["last"] = {
                    "category": result.get("category"),
                    "labels": result.get("labels", []),
                    "subject": result.get("subject", ""),
                    "reason": result.get("reason", ""),
                    "source": result.get("source"),
                    "taken": taken.isoformat(),
                    "time": dt_util.as_local(taken).isoformat(),
                    "relative": result.get("relative"),
                }
            if taken.date() == now.date():
                today = camera["today"]
                today["photos"] = today.get("photos", 0) + int(first)
                for label in labels:
                    today["counts"][label] = today["counts"].get(label, 0) + 1
        self._changed()

    def _changed(self) -> None:
        self._store.async_delay_save(lambda: self.data, 10)
        self.async_notify()

    async def async_remove(self) -> None:
        """Delete the stored statistics."""
        await self._store.async_remove()
