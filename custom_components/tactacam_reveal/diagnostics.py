"""Diagnostics download with credentials and personal details left out."""

from __future__ import annotations

import re
from typing import Any

from yarl import URL

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from .const import (
    CONF_AI_INSTRUCTIONS,
    CONF_CAMERAS,
    CONF_CLASSIFIER_TOKEN,
    CONF_CLASSIFIER_URL,
    CONF_NOTIFY_DEVICES,
    CONF_PASSWORD,
    CONF_SCENE_NOTES,
    CONF_USERNAME,
    classifier_mode,
)
from .coordinator import RevealConfigEntry

TO_REDACT = {CONF_USERNAME, CONF_PASSWORD, CONF_CLASSIFIER_TOKEN, CONF_NOTIFY_DEVICES}
TO_REDACT |= {CONF_AI_INSTRUCTIONS, CONF_SCENE_NOTES, CONF_CLASSIFIER_URL}
# Of a camera's status only what helps to find a problem: the rest has serial
# numbers and phone numbers in it.
STATUS_KEYS = ("batteryLevel", "signal", "firmware", "firmwareVersion")


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: RevealConfigEntry
) -> dict[str, Any]:
    """What a bug report needs."""
    coordinator = entry.runtime_data
    # People name cameras after places and neighbours: number them instead.
    numbers = {folder: f"camera_{i}" for i, folder in enumerate(coordinator.folders.values(), 1)}
    options = dict(entry.options)
    options[CONF_CAMERAS] = {
        numbers.get(folder, "former_camera"): settings
        for folder, settings in (options.get(CONF_CAMERAS) or {}).items()
    }
    model, videos, sorter = coordinator.model, coordinator.videos, coordinator.sorter
    server = URL(coordinator.classifier.url).host
    return {
        "entry": async_redact_data(dict(entry.data), TO_REDACT),
        "options": async_redact_data(options, TO_REDACT),
        "cameras": {
            numbers.get(coordinator.folders.get(camera_id), "?"): {
                "model": data["camera"].get("model"),
                "status": {
                    key: value
                    for key, value in (data["camera"].get("status") or {}).items()
                    if key in STATUS_KEYS
                },
                "photo_fields": sorted(data["photo"] or {}),
            }
            for camera_id, data in (coordinator.data or {}).items()
        },
        "classifier": {
            "mode": classifier_mode(coordinator.options),
            "server_online": coordinator.health.online,
            "server_version": coordinator.health.version,
            "built_in_model": (
                {
                    "state": model.state,
                    "problem": _plain(model.error, server),
                    "seconds_per_photo": model.seconds_per_photo,
                }
                if model
                else None
            ),
            "ai_task_entity": coordinator.classifier.ai_entity,
            "ai_task_entity_strong": coordinator.classifier.ai_entity_strong,
            "ai_fallback_error": _plain(coordinator.health.ai_error, server),
        },
        "usage": coordinator.stats.usage,
        "review_counts": {
            numbers.get(folder, "former_camera"): count
            for folder, count in coordinator.review.counts.items()
        },
        "seen_records": len(coordinator.seen),
        "waiting": {
            "photos": [_waiting(item, server) for item in sorter.waiting.items.values()],
            "videos": [_waiting(item, server) for item in videos.waiting.items.values()],
        },
        "video_requests": {
            "queued": len(videos.queue),
            "outstanding_since": (videos.pending or {}).get("requested_iso"),
            "last_result": bool(videos.last_result),
        },
        "batch": {
            "running": sorter.batch_running,
            "done": sorter.batch_done,
            "total": sorter.batch_total,
        },
    }


def _plain(error: str | None, server: str | None) -> str | None:
    """An error without the server's address and without paths, as those have the name
    of the camera in them."""
    if error and server:
        error = error.replace(server, "<server>")
    return error and re.sub(r"/[^'\"\s]*", "<path>", error)


def _waiting(item: dict[str, Any], server: str | None) -> dict[str, Any]:
    error = _plain(item.get("error"), server)
    return {"tries": item.get("tries"), "after": item.get("after"), "error": error}
