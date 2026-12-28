"""The gallery page: list the archive, make small pictures, pack downloads."""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Iterable, Iterator
from datetime import datetime, timedelta
import hmac
from http import HTTPStatus
from pathlib import Path
import secrets
import struct
import time
from typing import Any, NamedTuple
import zlib

from aiohttp import web
import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.components.http.auth import async_sign_path
from homeassistant.core import HomeAssistant
from homeassistant.helpers.http import KEY_AUTHENTICATED, KEY_HASS, HomeAssistantView
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .archive import (
    EVERYTHING,
    SIGHTINGS,
    UNSORTED,
    VIDEO,
    Item,
    archive_location,
    capture_time,
    friendly_name,
    locate_media,
    photo_of,
    scan,
    shrink,
    thumbnail_folder,
    video_of,
)
from .const import DOMAIN
from .coordinator import coordinators
from .labels import FALSE_POSITIVES, REFERENCE, UNCERTAIN, labels_of, pretty_category
from .photo_page import may_control
from .videos import async_frame

PAGE_SIZE = 60
THUMBNAIL_SIZE = 480
# A plain zip file cannot be larger, and no phone wants more at once.
MAX_BYTES = 4_000_000_000
MAX_FILES = 5000
DOWNLOAD_TIME = timedelta(hours=1)
DATA_DOWNLOADS = f"{DOMAIN}_downloads"
DATA_SECRET = f"{DOMAIN}_thumbnail_secret"


def _titles(hass: HomeAssistant) -> dict[str, str]:
    """Camera folder -> name of the camera."""
    return {
        folder: coordinator.camera_title(folder)
        for coordinator in coordinators(hass)
        for folder in coordinator.folders.values()
    }


# --------------------------------------------------------------------- listing

DAY = vol.Any(None, vol.Match(r"^\d{4}-\d{2}-\d{2}$"))
FILTER = {
    vol.Optional("camera"): vol.Any(None, str),
    vol.Optional("what", default=SIGHTINGS): str,
    vol.Optional("videos", default=False): bool,
    # The first and the last day.
    vol.Optional("since"): DAY,
    vol.Optional("until"): DAY,
}


def _select(items: Iterable[Item], wanted: dict[str, Any]) -> list[Item]:
    camera, since, until = wanted.get("camera"), wanted.get("since"), wanted.get("until")
    return [
        item
        for item in items
        if (not camera or item.camera == camera)
        and (not wanted["videos"] or item.has_clip)
        and (not since or item.taken[:10] >= since)
        and (not until or item.taken[:10] <= until)
        and item.is_in(wanted["what"])
    ]


def _counts(items: list[Item], wanted: dict[str, Any]) -> dict[str, Any]:
    """How much there is to see with every other choice of one filter."""
    here = [
        item
        for what in (EVERYTHING, REFERENCE)
        for item in _select(items, {**wanted, "what": what})
    ]
    labels = Counter(label for item in here for label in labels_of(item.folder))
    groups = (SIGHTINGS, UNCERTAIN, FALSE_POSITIVES, UNSORTED, REFERENCE, EVERYTHING)
    anywhere = _select(items, {**wanted, "camera": None})
    return {
        "labels": dict(sorted(labels.items())),
        "groups": {group: sum(item.is_in(group) for item in here) for group in groups},
        "cameras": dict(sorted(Counter(item.camera for item in anywhere).items())),
    }


def _to_do(hass: HomeAssistant, items: list[Item]) -> dict[str, Any]:
    """What could be done to see more: sort what is not sorted, and fetch older photos."""
    sortable = {"photos": 0, "videos": 0}
    for coordinator in coordinators(hass):
        if not coordinator.classifier.enabled or coordinator.sorter.batch_running:
            continue
        cameras = set(coordinator.own_folders(classified=True))
        for item in items:
            if (
                item.camera in cameras
                and coordinator.sorter.not_looked_at(item.path)
                # These are sorted without being asked for.
                and item.path not in coordinator.sorter.waiting
                and item.path not in coordinator.videos.waiting
            ):
                sortable["photos" if item.has_photo else "videos"] += 1
    return {"sortable": sortable, "older": any(c.older_possible for c in coordinators(hass))}


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/gallery",
        **FILTER,
        # Where the previous page ended.
        vol.Optional("after"): vol.Any(None, vol.All([str], vol.Length(min=3, max=3))),
        vol.Optional("limit", default=PAGE_SIZE): vol.All(int, vol.Range(min=1, max=200)),
    }
)
@websocket_api.async_response
async def ws_gallery(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """One page of the archive."""
    _, root = archive_location(hass)
    items = await hass.async_add_executor_job(scan, root)
    selected = _select(items, msg)
    page = selected
    if after := msg.get("after"):
        page = [item for item in selected if item[:3] < tuple(after)]
    page, more = page[: msg["limit"]], len(page) > msg["limit"]

    result: dict[str, Any] = {
        "items": [
            {
                "camera": item.camera,
                "file": item.name,
                "category": pretty_category(item.folder) if item.folder else "Not sorted yet",
                "taken": item.taken or None,
                "video": item.has_clip,
                "thumbnail": _thumbnail_link(hass, f"{item.camera}/{item.name}"),
            }
            for item in page
        ],
        "after": list(page[-1][:3]) if page and more else None,
        "total": len(selected),
    }
    if not after:
        result["counts"] = _counts(items, msg)
        result["titles"] = _titles(hass)
        if may_control(hass, connection.user):
            result |= _to_do(hass, items)
    connection.send_result(msg["id"], result)


# ------------------------------------------------------------------ thumbnails


def _key(hass: HomeAssistant, path: str, weeks_ago: int = 0) -> str:
    """What opens a small picture without signing in, for one to two weeks.

    A signature by Home Assistant is different in every answer, so that browsers
    would fetch all pictures again and again. It also ends with a restart, and
    every old link that a page still uses then counts as a failed login.
    """
    week = int(dt_util.utcnow().timestamp() // 604800) - weeks_ago
    secret = hass.data[DATA_SECRET].encode()
    return hmac.new(secret, f"{week}/{path}".encode(), "sha256").hexdigest()[:32]


def _thumbnail_link(hass: HomeAssistant, path: str) -> str:
    return f"/api/{DOMAIN}/thumbnail/{path}?key={_key(hass, path)}"


def _read(path: Path) -> bytes | None:
    return path.read_bytes() if path.is_file() else None


class ThumbnailView(HomeAssistantView):
    """A small version of a photo, or of a frame when there is only a clip."""

    url = f"/api/{DOMAIN}/thumbnail/{{camera}}/{{file}}"
    name = f"api:{DOMAIN}:thumbnail"
    requires_auth = False  # Checked below: by its key, or signed for an alert.

    def __init__(self) -> None:
        self._slots = asyncio.Semaphore(3)

    async def get(self, request: web.Request, camera: str, file: str) -> web.Response:
        """Answer from the cache, or make the picture now."""
        hass = request.app[KEY_HASS]
        given = request.query.get("key", "")
        keys = (_key(hass, f"{camera}/{file}", weeks_ago) for weeks_ago in (0, 1))
        if not request[KEY_AUTHENTICATED] and not any(
            hmac.compare_digest(given.encode(), key.encode()) for key in keys
        ):
            return web.Response(status=HTTPStatus.NOT_FOUND)
        _, root = archive_location(hass)
        path = await hass.async_add_executor_job(locate_media, root, f"{camera}/{file}")
        if path is None:
            return web.Response(status=HTTPStatus.NOT_FOUND)
        folder = thumbnail_folder(hass)
        # `path` is inside the archive, so these two names are safe.
        target = folder / path.relative_to(root.resolve()).parts[0] / f"{path.name}.jpg"
        content = await hass.async_add_executor_job(_read, target)
        if content is None:
            async with self._slots:
                picture: Path | bytes | None = path
                if path.name.endswith(VIDEO):
                    picture = await async_frame(hass, path)
                if picture is None:
                    return web.Response(status=HTTPStatus.NOT_FOUND)
                try:
                    content = await hass.async_add_executor_job(
                        shrink, picture, target, THUMBNAIL_SIZE
                    )
                except (OSError, ValueError):
                    # Browsers can show the part of a photo that did arrive.
                    content = await hass.async_add_executor_job(_read, path) or b""
                    if not content.startswith(b"\xff\xd8"):  # Not a picture after all.
                        return web.Response(status=HTTPStatus.NOT_FOUND)
        return web.Response(
            body=content,
            content_type="image/jpeg",
            headers={"Cache-Control": "private, max-age=604800, immutable"},
        )


# ------------------------------------------------------------------- downloads


class Packed(NamedTuple):
    """A file for the zip: where it is, its size, and its name in there."""

    source: str
    size: int
    name: str
    taken: datetime | None


class Download(NamedTuple):
    """A prepared zip."""

    made: float
    name: str
    files: list[Packed]


def _pack(
    root: Path, items: list[Item], titles: dict[str, str], *, photos: bool, videos: bool
) -> list[Packed]:
    """What goes into the zip, with a unique name for every file."""
    used: Counter[str] = Counter()
    packed = []
    for item in items:
        title = titles.get(item.camera) or item.camera.replace("_", " ")
        name = friendly_name(title, item.name, item.folder)
        used[name] += 1
        if used[name] > 1:
            name += f" ({used[name]})"
        for wanted, there, relative, ending in (
            (photos, item.has_photo, photo_of(item.path), ".jpg"),
            (videos, item.has_clip, video_of(item.path), ".mp4"),
        ):
            # It may have been sorted since the list was made.
            if wanted and there and (path := locate_media(root, relative)):
                packed.append(
                    Packed(relative, path.stat().st_size, name + ending, capture_time(item.stem))
                )
    return packed


# Photos and clips as [camera, file].
CHOSEN = vol.All([vol.All([str], vol.Length(min=2, max=2))], vol.Length(max=MAX_FILES))


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/download",
        # Either single items, or everything a filter shows with exceptions.
        vol.Exclusive("items", "what_to_pack"): CHOSEN,
        vol.Exclusive("filter", "what_to_pack"): FILTER,
        vol.Optional("except", default=[]): CHOSEN,
        vol.Optional("photos", default=True): bool,
        vol.Optional("videos", default=True): bool,
        # Only count, for the question what to download.
        vol.Optional("dry_run", default=False): bool,
    }
)
@websocket_api.async_response
async def ws_download(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Prepare a zip with photos and clips; answer with a link to it."""
    _, root = archive_location(hass)
    titles = _titles(hass)

    def prepare() -> list[Packed]:
        items = scan(root)
        if "items" in msg:
            chosen = {tuple(item) for item in msg["items"]}
            items = [item for item in items if (item.camera, item.name) in chosen]
        else:
            left_out = {tuple(item) for item in msg["except"]}
            items = _select(items, msg.get("filter") or {"what": SIGHTINGS, "videos": False})
            items = [item for item in items if (item.camera, item.name) not in left_out]
        return _pack(root, items, titles, photos=msg["photos"], videos=msg["videos"])

    files = await hass.async_add_executor_job(prepare)
    size = sum(file.size for file in files)
    result: dict[str, Any] = {
        "photos": sum(file.name.endswith(".jpg") for file in files),
        "videos": sum(file.name.endswith(".mp4") for file in files),
        "bytes": size,
    }
    if msg["dry_run"]:
        connection.send_result(msg["id"], result)
        return
    if not files:
        connection.send_error(msg["id"], "nothing", "There is nothing to download")
        return
    if size > MAX_BYTES or len(files) > MAX_FILES:
        connection.send_error(
            msg["id"],
            "too_much",
            f"That is too much at once: {MAX_FILES:,} files or 4 GB are the limit."
            " Choose fewer days.",
        )
        return
    downloads: dict[str, Download] = hass.data.setdefault(DATA_DOWNLOADS, {})
    oldest = time.monotonic() - DOWNLOAD_TIME.total_seconds()
    for key in [key for key, download in downloads.items() if download.made < oldest]:
        del downloads[key]
    key = secrets.token_urlsafe(16)
    result["name"] = f"Trail cameras {dt_util.now():%Y-%m-%d %H-%M}.zip"
    downloads[key] = Download(time.monotonic(), result["name"], files)
    result["url"] = async_sign_path(
        hass,
        f"/api/{DOMAIN}/download/{key}",
        DOWNLOAD_TIME,
        refresh_token_id=connection.refresh_token_id,
    )
    connection.send_result(msg["id"], result)


# Photos and clips are compressed already, so the zip only wraps them. Written
# here instead of with zipfile, which cannot tell the size of the whole file
# before it has written it: without it there is no progress on the phone.
_LOCAL = struct.Struct("<4s5H3L2H")
_CENTRAL = struct.Struct("<4s6H3L5H2L")
_END = struct.Struct("<4s4H2LH")
_UTF8 = 0x800


def zip_size(files: list[Packed]) -> int:
    """The exact size of the zip."""
    names = sum(len(file.name.encode()) for file in files)
    headers = len(files) * (_LOCAL.size + _CENTRAL.size) + 2 * names
    return headers + sum(file.size for file in files) + _END.size


def zip_parts(root: Path, files: list[Packed]) -> Iterator[bytes]:
    """The zip, one file at a time. Raises OSError when a file has changed."""
    directory = b""
    offset = 0
    for file in files:
        # Found by name: it may have been sorted since the list was made.
        path = locate_media(root, file.source)
        content = path.read_bytes() if path else b""
        if len(content) != file.size:
            raise OSError(f"{file.source} has changed")
        name = file.name.encode()
        taken = file.taken or datetime(1980, 1, 1)
        clock = taken.hour << 11 | taken.minute << 5 | taken.second // 2
        date = max(taken.year - 1980, 0) << 9 | taken.month << 5 | taken.day
        check = zlib.crc32(content)
        common = (clock, date, check, file.size, file.size, len(name), 0)
        yield _LOCAL.pack(b"PK\3\4", 20, _UTF8, 0, *common) + name
        yield content
        directory += _CENTRAL.pack(b"PK\1\2", 20, 20, _UTF8, 0, *common, 0, 0, 0, 0, offset) + name
        offset += _LOCAL.size + len(name) + file.size
    count = len(files)
    yield directory
    yield _END.pack(b"PK\5\6", 0, 0, count, count, len(directory), offset, 0)


class DownloadView(HomeAssistantView):
    """Sends a prepared zip without storing it anywhere."""

    url = f"/api/{DOMAIN}/download/{{key}}"
    name = f"api:{DOMAIN}:download"

    async def get(self, request: web.Request, key: str) -> web.StreamResponse:
        """Pack while sending."""
        hass = request.app[KEY_HASS]
        prepared: Download | None = hass.data.get(DATA_DOWNLOADS, {}).get(key)
        if prepared is None or time.monotonic() - prepared.made > DOWNLOAD_TIME.total_seconds():
            return web.Response(
                status=HTTPStatus.NOT_FOUND, text="This download is no longer available."
            )
        files = prepared.files
        _, root = archive_location(hass)
        response = web.StreamResponse(
            headers={
                "Content-Type": "application/zip",
                "Content-Length": str(zip_size(files)),
                "Content-Disposition": f'attachment; filename="{prepared.name}"',
                "Cache-Control": "no-store",
            }
        )
        await response.prepare(request)
        parts = zip_parts(root, files)
        while (part := await hass.async_add_executor_job(next, parts, None)) is not None:
            await response.write(part)
        await response.write_eof()
        return response


def _secret_store(hass: HomeAssistant) -> Store[dict[str, str]]:
    return Store(hass, 1, f"{DOMAIN}.thumbnails", private=True)


async def async_remove(hass: HomeAssistant) -> None:
    """Delete what is stored for the gallery."""
    await _secret_store(hass).async_remove()


async def async_register(hass: HomeAssistant) -> None:
    """Register the commands and links of the gallery."""
    store = _secret_store(hass)
    if not (stored := await store.async_load()):
        stored = {"secret": secrets.token_hex()}
        await store.async_save(stored)
    hass.data[DATA_SECRET] = stored["secret"]
    websocket_api.async_register_command(hass, ws_gallery)
    websocket_api.async_register_command(hass, ws_download)
    hass.http.register_view(ThumbnailView())
    hass.http.register_view(DownloadView())
