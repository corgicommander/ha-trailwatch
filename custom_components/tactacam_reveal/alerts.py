"""Decide which classified photos deserve a notification, and send them."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timedelta
import hashlib
import logging
from typing import Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util

from .const import (
    CONF_CAMERA_NOTIFY,
    CONF_CAMERAS,
    CONF_LABEL_ALIASES,
    CONF_NOTIFY_COOLDOWN,
    CONF_NOTIFY_DEVICES,
    CONF_ONLY_NOTIFY_LABELS,
    CONF_QUIET_LABELS,
    DEFAULT_LABEL_ALIASES,
    DEFAULT_NOTIFY_COOLDOWN,
    DEFAULT_QUIET_LABELS,
    DOMAIN,
    FRESH_HOURS,
)
from .labels import (
    common_name,
    parse_aliases,
    pretty_category,
    simplify,
    singular,
    split_labels,
)
from .photo_page import photo_page_path

_LOGGER = logging.getLogger(__name__)

ISSUE_PHONE_MISSING = "phone_missing"
# Older photos say in the alert when they were taken.
MENTION_TIME_AFTER = timedelta(minutes=30)


def age_of(taken: datetime | None) -> timedelta:
    """How long ago a photo was taken; its time is the camera's local time.

    Photos without a usable time, or from a camera whose clock runs ahead,
    count as just taken.
    """
    if taken is None:
        return timedelta(0)
    return max(dt_util.now().replace(tzinfo=None) - taken, timedelta(0))


def is_fresh(taken: datetime | None) -> bool:
    """Whether a photo is recent enough to be news."""
    return age_of(taken) <= timedelta(hours=FRESH_HOURS)


class LabelList:
    """A list of animals a user typed, such as "People, gray squirrels, bird"."""

    def __init__(self, text: str | None, aliases: dict[str, str]) -> None:
        labels = split_labels(text, aliases)
        # Labels are short, so "wild turkeys" has to match "turkey" as well.
        self.labels = {*labels, *map(simplify, labels), *map(singular, labels)}

    def __bool__(self) -> bool:
        return bool(self.labels)

    def matching(self, labels: Iterable[str], groups: dict[str, str] | None = None) -> set[str]:
        """The labels on the list, by their own, their short or their group's name."""
        groups = groups or {}
        return {
            label
            for label in labels
            if not self.labels.isdisjoint(
                {label, common_name(label).replace(" ", "_"), groups.get(label, label)}
            )
        }


class AlertPolicy:
    """Per-camera notification rules plus a cooldown for photo bursts."""

    def __init__(self, hass: HomeAssistant, options: dict[str, Any]) -> None:
        self.hass = hass
        self.devices: list[str] = list(options.get(CONF_NOTIFY_DEVICES) or [])
        self.cooldown = timedelta(
            minutes=int(options.get(CONF_NOTIFY_COOLDOWN, DEFAULT_NOTIFY_COOLDOWN))
        )
        self._aliases = parse_aliases(options.get(CONF_LABEL_ALIASES, DEFAULT_LABEL_ALIASES))
        self.quiet = self.labels(options.get(CONF_QUIET_LABELS, DEFAULT_QUIET_LABELS))
        self.only = self.labels(options.get(CONF_ONLY_NOTIFY_LABELS))
        self.cameras: dict[str, dict[str, Any]] = options.get(CONF_CAMERAS) or {}
        # "<camera folder>/<label>" -> time; stored, so that the pause between
        # alerts outlasts a restart.
        self.last_sent: dict[str, str] = {}

    def labels(self, text: str | None) -> LabelList:
        """Read a list of animals as the user would mean it."""
        return LabelList(text, self._aliases)

    def rules_for(self, folder: str) -> tuple[bool, LabelList, LabelList]:
        """(notifications on, only-notify labels, never-notify labels)."""
        camera = self.cameras.get(folder) or {}
        only = camera.get(CONF_ONLY_NOTIFY_LABELS)
        quiet = camera.get(CONF_QUIET_LABELS)
        return (
            camera.get(CONF_CAMERA_NOTIFY, True),
            self.labels(only) if only else self.only,
            self.labels(quiet) if quiet else self.quiet,
        )

    def decide(
        self, folder: str, labels: Iterable[str], groups: dict[str, str] | None = None
    ) -> tuple[bool, str | None]:
        """Return (notify, why not) for newly seen labels.

        Records the alert for the cooldown.
        """
        labels = set(labels)
        if not labels:
            return False, "not a sighting"
        enabled, only, quiet = self.rules_for(folder)
        if not enabled:
            return False, "notifications are off for this camera"
        # Naming an animal counts more than its group: "only robin, never bird".
        wanted = labels - (quiet.matching(labels, groups) - only.matching(labels))
        if not wanted:
            return False, "only quiet labels"
        if only:
            wanted = only.matching(wanted, groups)
            if not wanted:
                return False, "not on the notify list"
        now = dt_util.utcnow()
        recent = {
            key: sent
            for key, sent in self.last_sent.items()
            if now - datetime.fromisoformat(sent) < self.cooldown
        }
        if all(f"{folder}/{label}" in recent for label in wanted):
            return False, "cooldown"
        self.last_sent.clear()
        self.last_sent |= recent | {f"{folder}/{label}": now.isoformat() for label in wanted}
        return True, None

    async def async_send(self, data: dict[str, Any], taken: datetime | None) -> None:
        """Push a photo notification to every configured phone."""
        # Tapping opens the photo page (save, share, request video, close).
        # Plain query parameters: media-browser deep links do not survive the
        # iOS app's URL handling.
        relative = data.get("relative") or ""
        message = data.get("reason") or data.get("subject") or "New sighting"
        if taken and (age := age_of(taken)) > MENTION_TIME_AFTER:
            style = "%H:%M" if age < timedelta(hours=12) else "%a %H:%M"
            message = f"Taken {taken.strftime(style)}. {message}"
        camera = data.get("camera_name") or "Trail camera"
        title = f"{camera}: {pretty_category(data.get('category') or '')}"
        await self._async_push(title, message, relative, image=data.get("image_url"))

    async def async_video_ready(self, camera: str, relative: str) -> None:
        """Tell that a video somebody asked for has arrived."""
        await self._async_push(camera, "The video you asked for is here.", relative)

    async def _async_push(self, title: str, message: str, relative: str, **data: Any) -> None:
        """Send to every phone; one that fails must not stop the others."""
        page = photo_page_path(relative)
        # The same for a photo and its video, so that the later message replaces the
        # first. Apple allows 64 characters.
        tag = hashlib.sha256(page.encode()).hexdigest()[:32]
        data |= {"url": page, "clickAction": page, "group": DOMAIN, "tag": tag}
        payload = {"title": title, "message": message, "data": data}
        self.async_check_phones()
        for device_id in self.devices:
            if not (service := self._notify_service(device_id)):
                continue
            try:
                await self.hass.services.async_call("notify", service, payload, blocking=True)
            except Exception:
                _LOGGER.exception("Unable to send a sighting to mobile device %s", device_id)

    def _notify_service(self, device_id: str) -> str | None:
        """The notify action of a phone, or None when it is gone."""
        from homeassistant.components.mobile_app.util import (
            get_notify_service,
            webhook_id_from_device_id,
        )

        try:
            webhook_id = webhook_id_from_device_id(self.hass, device_id)
            return get_notify_service(self.hass, webhook_id) if webhook_id else None
        except KeyError:  # The app integration is not completely set up.
            return None

    @callback
    def async_stop(self) -> None:
        """Take back the notice: whoever starts next knows better."""
        ir.async_delete_issue(self.hass, DOMAIN, ISSUE_PHONE_MISSING)

    @callback
    def async_check_phones(self) -> None:
        """Report phones that alerts cannot reach any more."""
        count = sum(self._notify_service(device_id) is None for device_id in self.devices)
        if not count:
            ir.async_delete_issue(self.hass, DOMAIN, ISSUE_PHONE_MISSING)
            return
        _LOGGER.warning("%s of the phones chosen for alerts can no longer be reached", count)
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            ISSUE_PHONE_MISSING,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=ISSUE_PHONE_MISSING,
            translation_placeholders={"count": str(count)},
        )
