"""Browse the archive under Media → Tactacam Reveal."""

from __future__ import annotations

import mimetypes
from pathlib import Path

from homeassistant.components.media_player import BrowseError, MediaClass
from homeassistant.components.media_source import (
    BrowseMediaSource,
    MediaSource,
    MediaSourceItem,
    PlayMedia,
    Unresolvable,
)
from homeassistant.core import HomeAssistant

from .archive import (
    PHOTO,
    all_sightings,
    archive_location,
    camera_of,
    captured_text,
    locate_media,
    sort_key,
)
from .const import DOMAIN
from .coordinator import coordinators
from .labels import NON_SIGHTING_FOLDERS, pretty_category

ALL_SIGHTINGS = "__all_sightings__"
ALL_SIGHTINGS_LIMIT = 500


def _newest_first_key(entry: Path) -> str:
    return sort_key(entry.name)


async def async_get_media_source(hass: HomeAssistant) -> RevealMediaSource:
    """Set up the media source."""
    return RevealMediaSource(hass)


class RevealMediaSource(MediaSource):
    """The photos and clips by camera and by what is in them."""

    name = "Tactacam Reveal"

    def __init__(self, hass: HomeAssistant) -> None:
        super().__init__(DOMAIN)
        self.hass = hass
        self._titles: dict[str, str] = {}

    def _path(self, identifier: str | None) -> Path:
        _, root = archive_location(self.hass)
        root = root.resolve()
        candidate = (root / (identifier or "")).resolve()
        try:
            candidate.relative_to(root)
        except ValueError as err:
            raise Unresolvable("Invalid Reveal media path") from err
        return candidate

    async def async_resolve_media(self, item: MediaSourceItem) -> PlayMedia:
        source_id, root = archive_location(self.hass)
        path = await self.hass.async_add_executor_job(locate_media, root, item.identifier or "")
        if path is None:
            raise Unresolvable("Reveal media file no longer exists")
        mime_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        relative = path.relative_to(root.resolve()).as_posix()
        return PlayMedia(
            f"/media/{source_id}/tactacam_reveal/{relative}",
            mime_type,
            path=path,
        )

    async def async_browse_media(self, item: MediaSourceItem) -> BrowseMediaSource:
        identifier = item.identifier or ""
        # Read here: the rest runs in a thread, next to the event loop.
        self._titles = {
            folder: coordinator.camera_title(folder)
            for coordinator in coordinators(self.hass)
            for folder in coordinator.folders.values()
        }
        if identifier == ALL_SIGHTINGS:
            return await self.hass.async_add_executor_job(self._build_all_sightings)
        path = self._path(identifier)
        if not await self.hass.async_add_executor_job(path.exists):
            if not identifier:
                await self.hass.async_add_executor_job(path.mkdir, 0o755, True, True)
            else:
                raise BrowseError("Reveal media folder does not exist")
        return await self.hass.async_add_executor_job(self._build_item, path, identifier)

    def _camera_title(self, folder: str) -> str:
        return self._titles.get(folder) or folder.replace("_", " ")

    def _file_item(
        self, path: Path, identifier: str, title: str | None = None
    ) -> BrowseMediaSource | None:
        mime_type = mimetypes.guess_type(path.name)[0]
        if not mime_type or not mime_type.startswith(("image/", "video/")):
            return None
        media_class = MediaClass.VIDEO if mime_type.startswith("video/") else MediaClass.IMAGE
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=identifier,
            media_class=media_class,
            media_content_type=mime_type,
            title=title or captured_text(path.name) or path.name,
            can_play=True,
            can_expand=False,
            thumbnail=(
                f"/media/{archive_location(self.hass)[0]}/{DOMAIN}/{identifier}"
                if media_class == MediaClass.IMAGE
                else None
            ),
        )

    def _folder_item(
        self, identifier: str, title: str, newest: str | None = None
    ) -> BrowseMediaSource:
        thumbnail = None
        if newest:
            thumbnail = f"/media/{archive_location(self.hass)[0]}/{DOMAIN}/{newest}"
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=identifier,
            media_class=MediaClass.DIRECTORY,
            media_content_type="",
            title=title,
            can_play=False,
            can_expand=True,
            thumbnail=thumbnail,
        )

    def _build_all_sightings(self) -> BrowseMediaSource:
        _, root = archive_location(self.hass)
        children = []
        for relative in all_sightings(root, ALL_SIGHTINGS_LIMIT):
            camera, folder, name = relative.split("/", 2)
            title = f"{self._camera_title(camera)} · {pretty_category(folder)}"
            if taken := captured_text(name):
                title += f" · {taken}"
            child = self._file_item(Path(name), relative, title)
            if child:
                children.append(child)
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=ALL_SIGHTINGS,
            media_class=MediaClass.DIRECTORY,
            media_content_type="",
            title="All sightings",
            can_play=False,
            can_expand=True,
            children=children,
            children_media_class=MediaClass.IMAGE,
        )

    def _build_item(self, path: Path, identifier: str) -> BrowseMediaSource:
        if path.is_file():
            return self._file_item(path, identifier)
        depth = identifier.count("/") + 1 if identifier else 0
        children = []
        if depth == 0:
            # Root: all sightings across cameras, then one folder per camera.
            children.append(self._folder_item(ALL_SIGHTINGS, "All sightings"))
            cameras = [e.name for e in path.iterdir() if e.is_dir() and e.name[0] not in ".@"]
            children += [
                self._folder_item(name, self._camera_title(name)) for name in sorted(cameras)
            ]
        elif depth == 1:
            # Camera: sighting folders first, then review/empty/reference, then
            # photos not sorted yet. Folder titles carry their photo counts.
            folders = [
                e for e in path.iterdir() if e.is_dir() and not e.name.startswith((".", "@"))
            ]
            folders.sort(key=lambda e: (e.name in NON_SIGHTING_FOLDERS, e.name))
            for entry in folders:
                photos = [p for p in entry.iterdir() if p.name.endswith(PHOTO)]
                newest = max(photos, key=_newest_first_key, default=None)
                children.append(
                    self._folder_item(
                        f"{identifier}/{entry.name}",
                        f"{pretty_category(entry.name)} ({len(photos)})",
                        f"{identifier}/{entry.name}/{newest.name}" if newest else None,
                    )
                )
            files = sorted(
                (e for e in path.iterdir() if e.is_file()),
                key=_newest_first_key,
                reverse=True,
            )
            children += [c for e in files if (c := self._file_item(e, f"{identifier}/{e.name}"))]
        elif depth == 2 and path.is_dir():
            files = sorted(
                (e for e in path.rglob("*") if e.is_file() and not e.name.startswith(".")),
                key=_newest_first_key,
                reverse=True,
            )
            children += [
                c
                for e in files
                if (c := self._file_item(e, f"{identifier}/{e.relative_to(path).as_posix()}"))
            ]
        title = "Tactacam Reveal"
        if depth == 1:
            title = self._camera_title(camera_of(identifier))
        elif depth == 2:
            title = pretty_category(path.name)
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=identifier or None,
            media_class=MediaClass.APP if not identifier else MediaClass.DIRECTORY,
            media_content_type="",
            title=title,
            can_play=False,
            can_expand=True,
            children=children,
            children_media_class=MediaClass.DIRECTORY,
        )
