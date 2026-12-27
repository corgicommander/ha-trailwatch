"""Trailwatch: archive, sort and announce Tactacam Reveal trail camera photos."""

from __future__ import annotations

from functools import partial
import hashlib
from pathlib import Path
import shutil
from typing import Any

import voluptuous as vol

from homeassistant.components.frontend import add_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.exceptions import ServiceValidationError, Unauthorized, UnknownUser
from homeassistant.helpers import issue_registry as ir
import homeassistant.helpers.config_validation as cv
from homeassistant.helpers.device_registry import DeviceEntry
from homeassistant.helpers.service import async_register_admin_service
from homeassistant.helpers.typing import ConfigType

from . import gallery
from .api import RevealApi
from .archive import (
    PHOTO,
    archive_location,
    camera_of,
    locate_relative,
    media_id_for,
    photo_of,
    relative_from_media_id,
)
from .classifier import NotClassifiedError
from .const import CONF_PASSWORD, CONF_USERNAME, DOMAIN
from .coordinator import (
    RevealConfigEntry,
    RevealCoordinator,
    coordinator_of,
    coordinators,
)
from .labels import REFERENCE, folder_name
from .photo_page import async_register_panels, async_register_websocket, may_control
from .videos import ISSUE_COPIES

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.CAMERA,
    Platform.IMAGE,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.TEXT,
]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

MEDIA_SCHEMA = vol.Schema({vol.Required("media_content_id"): cv.string})
SORT_MEDIA_SCHEMA = MEDIA_SCHEMA.extend({vol.Required("category"): cv.string})
CLASSIFY_MEDIA_SCHEMA = MEDIA_SCHEMA.extend(
    {
        vol.Optional("sort", default=True): cv.boolean,
        vol.Optional("fire_event", default=False): cv.boolean,
    }
)
CLASSIFY_ARCHIVE_SCHEMA = vol.Schema(
    {
        vol.Optional("camera"): cv.string,
        vol.Optional("since"): cv.date,
        vol.Optional("until"): cv.date,
        vol.Optional("include_sorted", default=False): cv.boolean,
        vol.Optional("include_by_hand", default=False): cv.boolean,
    }
)

WWW = Path(__file__).parent / "www"
WWW_URL = "/tactacam_reveal"


async def _async_register_frontend(hass: HomeAssistant) -> None:
    """Serve the pages and the review card, which every dashboard loads by itself."""

    def fingerprint() -> str:
        digest = hashlib.sha256()
        for path in sorted(WWW.glob("*.js")):
            digest.update(path.read_bytes())
        return digest.hexdigest()[:12]

    # The files are in a folder named after their content, so that browsers and
    # the frontend's service worker never mix old and new ones after an update.
    url = f"{WWW_URL}/{await hass.async_add_executor_job(fingerprint)}"
    await hass.http.async_register_static_paths(
        [
            StaticPathConfig(url, str(WWW), cache_headers=True),
            # The address before 1.1, which the app's cache may still ask for.
            StaticPathConfig(WWW_URL, str(WWW), cache_headers=False),
        ]
    )
    add_extra_js_url(hass, f"{url}/tactacam-review-card.js")
    await async_register_panels(hass, url)
    async_register_websocket(hass)
    await gallery.async_register(hass)


async def _async_find(hass: HomeAssistant, call: ServiceCall) -> tuple[RevealCoordinator, str]:
    """The account and the archived photo that a service call is about."""
    if call.context.user_id:  # Any signed-in user could call it. Automations may.
        user = await hass.auth.async_get_user(call.context.user_id)
        if user is None:
            raise UnknownUser(context=call.context)
        if not may_control(hass, user):
            raise Unauthorized(context=call.context)
    if not coordinators(hass):
        raise ServiceValidationError("Trailwatch is not running")
    media_id = call.data["media_content_id"]
    relative = relative_from_media_id(hass, media_id)
    if not relative:
        raise ServiceValidationError(f"Not a Tactacam Reveal media item: {media_id}")
    _, root = archive_location(hass)
    # A clip is sorted by its photo; the two always stay together.
    found = await hass.async_add_executor_job(
        locate_relative, root, photo_of(relative)
    ) or await hass.async_add_executor_job(locate_relative, root, relative)
    if found is None:
        raise ServiceValidationError(f"Media file not found: {relative}")
    return coordinator_of(hass, camera_of(found)), found


def _can_classify(coordinator: RevealCoordinator) -> None:
    if not coordinator.classifier.enabled:
        raise ServiceValidationError(
            "Turn on the built-in model, or set a classifier server or an AI Task entity,"
            " in the integration's options"
        )


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register what exists once, however many accounts there are."""
    await _async_register_frontend(hass)

    async def async_sort_media(call: ServiceCall) -> dict[str, Any]:
        """Move an archived photo (and its video) into a category subfolder."""
        coordinator, relative = await _async_find(hass, call)
        # An empty category has always meant "nothing in it".
        category = call.data["category"].strip() or "falsepositives"
        try:
            moved = await coordinator.review.async_sort(category, relative)
        except ValueError as err:
            raise ServiceValidationError(str(err)) from err
        return {"category": moved.split("/")[1], "media_content_id": media_id_for(hass, moved)}

    async def async_set_reference(call: ServiceCall) -> dict[str, Any]:
        """Use an archived photo as its camera's empty-scene reference."""
        coordinator, relative = await _async_find(hass, call)
        try:
            moved = await coordinator.review.async_sort(REFERENCE, relative)
        except ValueError as err:
            raise ServiceValidationError(str(err)) from err
        return {"media_content_id": media_id_for(hass, moved)}

    async def async_classify_media(call: ServiceCall) -> dict[str, Any]:
        """Classify an archived photo with the configured classifiers."""
        coordinator, relative = await _async_find(hass, call)
        _can_classify(coordinator)
        if not relative.endswith(PHOTO):
            raise ServiceValidationError("This video has no photo that could be classified")
        try:
            return await coordinator.sorter.async_classify(
                relative, sort=call.data["sort"], fire_event=call.data["fire_event"]
            )
        except (NotClassifiedError, FileNotFoundError) as err:
            raise ServiceValidationError(f"Unable to classify {relative}: {err}") from err

    async def async_classify_archive(call: ServiceCall) -> dict[str, Any]:
        """Classify and sort archived photos in the background."""
        camera = call.data.get("camera")
        running = coordinators(hass)
        if camera:
            folders = {f: c for c in running for f in c.own_folders()}
            folder = folder_name(camera, {f: c.camera_title(f) for f, c in folders.items()})
            if folder is None:
                raise ServiceValidationError(
                    f"No camera named {camera}; there are: {', '.join(sorted(folders)) or 'none'}"
                )
            running = [folders[folder]]
            camera = folder
        elif not running:
            raise ServiceValidationError("Trailwatch is not running")
        queued = 0
        for coordinator in running:
            _can_classify(coordinator)
            try:
                queued += await coordinator.sorter.async_sort_archive(
                    camera,
                    str(call.data["since"]) if "since" in call.data else None,
                    str(call.data["until"]) if "until" in call.data else None,
                    call.data["include_sorted"],
                    call.data["include_by_hand"],
                )
            except RuntimeError as err:
                raise ServiceValidationError(str(err)) from err
        return {"queued": queued}

    for name, handler, schema in (
        ("sort_media", async_sort_media, SORT_MEDIA_SCHEMA),
        ("relabel", async_sort_media, SORT_MEDIA_SCHEMA),
        ("set_reference", async_set_reference, MEDIA_SCHEMA),
        ("classify_media", async_classify_media, CLASSIFY_MEDIA_SCHEMA),
    ):
        hass.services.async_register(
            DOMAIN, name, handler, schema=schema, supports_response=SupportsResponse.OPTIONAL
        )
    # It can re-label the whole archive and cost AI calls. Automations may use it.
    async_register_admin_service(
        hass,
        DOMAIN,
        "classify_archive",
        async_classify_archive,
        schema=CLASSIFY_ARCHIVE_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: RevealConfigEntry) -> bool:
    """Set up one Reveal account."""
    if entry.title.startswith("Tactacam Reveal ("):
        # Old titles carried a camera count that went stale as cameras were added.
        hass.config_entries.async_update_entry(entry, title="Tactacam Reveal")
    api = RevealApi(hass, entry.data[CONF_USERNAME], entry.data[CONF_PASSWORD])
    coordinator = RevealCoordinator(hass, api, entry)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    try:
        await coordinator.async_start()
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except BaseException:
        await coordinator.async_stop()
        raise
    return True


async def async_unload_entry(hass: HomeAssistant, entry: RevealConfigEntry) -> bool:
    """Stop an account; its work is written down and continues at the next start."""
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    await entry.runtime_data.async_stop()
    return True


async def async_remove_entry(hass: HomeAssistant, entry: RevealConfigEntry) -> None:
    """Delete what was stored about an account. Photos stay where they are."""
    api = RevealApi(hass, entry.data[CONF_USERNAME], entry.data[CONF_PASSWORD])
    await RevealCoordinator(hass, api, entry).async_remove_stores()
    if not hass.config_entries.async_entries(DOMAIN):
        await gallery.async_remove(hass)
        # The model and small pictures. It is not shown anywhere, so nobody would find it.
        cache = hass.config.cache_path(DOMAIN)
        await hass.async_add_executor_job(partial(shutil.rmtree, cache, ignore_errors=True))
    ir.async_delete_issue(hass, DOMAIN, ISSUE_COPIES)


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: RevealConfigEntry, device: DeviceEntry
) -> bool:
    """Allow deleting the device of a camera the account no longer has."""
    if (coordinator := getattr(entry, "runtime_data", None)) is None:
        return False  # Reveal cannot be reached, so nobody knows which cameras there are.
    present = {*(coordinator.data or {}), entry.entry_id}
    return not any(domain == DOMAIN and key in present for domain, key in device.identifiers)
