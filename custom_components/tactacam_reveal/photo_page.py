"""The photo page that phone alerts open: /tactacam-photo?camera=<folder>&file=<name>.

Plain query parameters (no percent-encoding) survive the iOS app's link
handling, unlike media-browser deep links. The page itself is
www/photo-page.js; the gallery and the review card use the commands here too.
"""

from __future__ import annotations

from datetime import timedelta
import re
from typing import TYPE_CHECKING, Any

import voluptuous as vol

from homeassistant.auth.models import User
from homeassistant.auth.permissions.const import POLICY_CONTROL
from homeassistant.components import panel_custom, websocket_api
from homeassistant.components.http.auth import async_sign_path
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from .archive import (
    PHOTO,
    archive_location,
    camera_of,
    capture_time,
    folder_of,
    friendly_name,
    locate_relative,
    media_url_path,
    video_of,
)
from .const import DOMAIN
from .labels import pretty_category

if TYPE_CHECKING:
    from .coordinator import RevealCoordinator

PANEL_PATH = "tactacam-photo"
SAFE_NAME = re.compile(r"[\w.-]+")
PHOTO_SCHEMA = {vol.Required("camera"): str, vol.Required("file"): str}


def photo_page_path(relative: str) -> str:
    """Frontend path of the photo page for an archived photo."""
    return f"/{PANEL_PATH}?camera={camera_of(relative)}&file={relative.rsplit('/', 1)[-1]}"


def _photo_id(name: str) -> str | None:
    """Reveal photo id from '<date>_<time>_<photo id>_photo.jpg'."""
    parts = name.removesuffix(PHOTO).split("_", 2)
    return parts[2] if len(parts) == 3 else None


def _coordinator(hass: HomeAssistant, camera: str) -> RevealCoordinator | None:
    from .coordinator import coordinator_of

    return coordinator_of(hass, camera)


async def _async_locate(hass: HomeAssistant, camera: str, file: str) -> str | None:
    if not (SAFE_NAME.fullmatch(camera) and SAFE_NAME.fullmatch(file)):
        return None
    _, root = archive_location(hass)
    return await hass.async_add_executor_job(locate_relative, root, f"{camera}/{file}")


def may_control(hass: HomeAssistant, user: User) -> bool:
    """Whether a user may sort photos and request videos: the same as for
    the review entities, so that a read-only account stays read-only."""
    if user.is_admin:
        return True
    registry = er.async_get(hass)
    return any(
        entity.translation_key == "review_sort_as"
        and user.permissions.check_entity(entity.entity_id, POLICY_CONTROL)
        for entity in registry.entities.values()
        if entity.platform == DOMAIN
    )


@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/photo", **PHOTO_SCHEMA})
@websocket_api.async_response
async def ws_photo(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Where a photo is now (it may have been sorted), with signed links."""
    relative = await _async_locate(hass, msg["camera"], msg["file"])
    if relative is None:
        connection.send_error(msg["id"], "not_found", "This photo is no longer in the archive")
        return
    _, root = archive_location(hass)
    name = relative.rsplit("/", 1)[-1]
    clip = video_of(relative)
    has_photo = relative.endswith(PHOTO)
    has_clip = await hass.async_add_executor_job((root / clip).is_file)
    camera, folder = camera_of(relative), folder_of(relative)
    coordinator = _coordinator(hass, camera)
    title = coordinator.camera_title(camera) if coordinator else camera.replace("_", " ")
    taken = capture_time(name)

    def sign(path: str) -> str:
        return async_sign_path(
            hass,
            media_url_path(hass, path),
            timedelta(hours=12),
            refresh_token_id=connection.refresh_token_id,
        )

    if has_clip:
        video = "downloaded"
    elif "-V-" not in name or coordinator is None:
        video = "none"
    else:
        video = coordinator.videos.state_of(_photo_id(name))
    connection.send_result(
        msg["id"],
        {
            "camera": camera,
            "camera_name": title,
            "folder": folder,
            "category": pretty_category(folder) if folder else "Not sorted yet",
            "taken": taken.isoformat() if taken else None,
            "file": name,
            "download_name": friendly_name(title, name, folder),
            "photo_url": sign(relative) if has_photo else None,
            "video_url": sign(clip) if has_clip else None,
            "video": video,
            "video_message": coordinator.videos.last_result if coordinator else None,
            "labels": coordinator.review.labels if coordinator else [],
            "can_edit": coordinator is not None and may_control(hass, connection.user),
        },
    )


@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/request_video", **PHOTO_SCHEMA})
@websocket_api.async_response
async def ws_request_video(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Ask Reveal for the video behind a photo (queued: one at a time)."""
    if not may_control(hass, connection.user):
        connection.send_error(msg["id"], websocket_api.ERR_UNAUTHORIZED, "Not allowed")
        return
    coordinator = _coordinator(hass, msg["camera"])
    if coordinator is None:
        connection.send_error(
            msg["id"], "not_running", "Trailwatch is not running right now. Try again in a minute."
        )
        return
    relative = await _async_locate(hass, msg["camera"], msg["file"])
    name = relative.rsplit("/", 1)[-1] if relative else ""
    photo_id = _photo_id(name)
    if relative is None or not photo_id or "-V-" not in name:
        connection.send_error(msg["id"], "not_available", "This photo has no video to request")
        return
    folder = camera_of(relative)
    camera_id = next(
        (key for key, own in coordinator.folders.items() if own == folder),
        photo_id.split("-", 1)[0],
    )
    coordinator.videos.async_request(
        {"photo_id": photo_id, "camera_id": camera_id, "relative": relative, "labels": []},
        by_hand=True,
    )
    # Nearly always Reveal answers at once, and then the page can say so.
    await coordinator.videos.async_settle(5)
    connection.send_result(
        msg["id"],
        {
            "video": coordinator.videos.state_of(photo_id),
            "message": coordinator.videos.last_result,
        },
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/sort",
        **PHOTO_SCHEMA,
        # A label, "falsepositives" or "reference".
        vol.Required("label"): vol.All(str, vol.Length(min=1, max=60)),
    }
)
@websocket_api.async_response
async def ws_sort(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """File exactly the photo the user is looking at under a label."""

    async def sort(coordinator: RevealCoordinator, relative: str) -> dict[str, Any]:
        moved = await coordinator.review.async_sort(msg["label"], relative)
        return {"category": pretty_category(folder_of(moved) or ""), "folder": folder_of(moved)}

    await _async_review(hass, connection, msg, sort)


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/review",
        **PHOTO_SCHEMA,
        vol.Required("action"): vol.In(["undo", "ask_ai"]),
    }
)
@websocket_api.async_response
async def ws_review(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Take back the last sorting, or ask the AI about a photo."""

    async def act(coordinator: RevealCoordinator, relative: str) -> dict[str, Any]:
        if msg["action"] == "ask_ai":
            await coordinator.review.async_ask_ai(relative)
            return {}
        last = coordinator.review.last
        if not last or last["file"] != msg["file"]:
            raise ValueError("Something else was sorted in the meantime")
        return {"relative": await coordinator.review.async_undo()}

    await _async_review(hass, connection, msg, act)


async def _async_review(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
    action: Any,
) -> None:
    """Run an action on a photo and turn problems into a message for the user."""
    if not may_control(hass, connection.user):
        connection.send_error(msg["id"], websocket_api.ERR_UNAUTHORIZED, "Not allowed")
        return
    coordinator = _coordinator(hass, msg["camera"])
    relative = await _async_locate(hass, msg["camera"], msg["file"])
    if coordinator is None:
        connection.send_error(
            msg["id"], "not_running", "Trailwatch is not running right now. Try again in a minute."
        )
    elif relative is None:
        await coordinator.review.async_refresh()
        connection.send_error(msg["id"], "not_found", "This photo is no longer in the archive")
    else:
        try:
            connection.send_result(msg["id"], await action(coordinator, relative))
        except (ValueError, HomeAssistantError, OSError) as err:
            connection.send_error(msg["id"], "failed", str(err) or type(err).__name__)
        except Exception as err:  # AI provider errors: show them, don't crash.
            connection.send_error(msg["id"], "failed", f"The AI request failed: {err}")


@callback
def async_register_websocket(hass: HomeAssistant) -> None:
    """Register the commands of the photo page and the review card."""
    for command in (ws_photo, ws_request_video, ws_sort, ws_review):
        websocket_api.async_register_command(hass, command)


async def async_register_panels(hass: HomeAssistant, url: str) -> None:
    """Register the gallery in the sidebar, and the photo page without an entry.

    Both fill the screen and keep clear of a phone's notch themselves: padding
    around them would push their lower end off the screen.
    """
    await panel_custom.async_register_panel(
        hass,
        frontend_url_path="trailwatch",
        webcomponent_name="trailwatch-gallery",
        module_url=f"{url}/gallery.js",
        sidebar_title="Trail cameras",
        sidebar_icon="mdi:paw",
        require_admin=False,
        handle_safe_area=True,
    )
    await panel_custom.async_register_panel(
        hass,
        frontend_url_path=PANEL_PATH,
        webcomponent_name="tactacam-photo-panel",
        module_url=f"{url}/photo-page.js",
        require_admin=False,
        handle_safe_area=True,
    )
