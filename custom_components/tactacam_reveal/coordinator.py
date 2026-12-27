"""Poll Reveal, archive new photos, and own everything one account needs."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Coroutine
from datetime import timedelta
import logging
from pathlib import Path
import re
from typing import Any
from urllib.parse import urlparse

from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.event import async_track_time_change
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .alerts import AlertPolicy, is_fresh
from .api import RevealApi, RevealAuthenticationError, RevealError, RevealRefusedError
from .archive import (
    PHOTO,
    archive_location,
    clean_thumbnails,
    delete_old_false_positives,
    folder_of,
    locate_relative,
    media_id_for,
    remove_leftovers,
    reveal_time,
    safe_name,
    thumbnail_folder,
    with_zone,
    write_atomic,
)
from .classifier import MediaClassifier
from .const import (
    CLASSIFIER_BUILT_IN,
    CONF_CAMERA_CLASSIFY,
    CONF_CAMERAS,
    CONF_DOWNLOAD_PHOTOS,
    CONF_FALSE_POSITIVE_RETENTION_DAYS,
    CONF_PERSISTENT_NOTIFICATIONS,
    CONF_SCAN_INTERVAL,
    DEFAULT_BACKLOG_DAYS,
    DOMAIN,
    EVENT_NEW_MEDIA,
    STORAGE_VERSION,
    UPDATE_INTERVAL_MINUTES,
    classifier_mode,
)
from .health import ClassifierHealth
from .local_model import LocalModel, async_get_model
from .review import ReviewQueue
from .sorting import PhotoSorter, taken_at
from .stats import TactacamStats
from .videos import VideoManager

_LOGGER = logging.getLogger(__name__)

type RevealConfigEntry = ConfigEntry[RevealCoordinator]

SEEN_LIMIT = 20000
# Photos per request, and how many requests to look back for older ones: for
# all there are, and after an outage.
PAGE_SIZE = 100
ALL_PAGES = 100
CATCH_UP_PAGES = 10


def coordinators(hass: HomeAssistant) -> list[RevealCoordinator]:
    """The coordinators of all accounts that are up and running."""
    return [entry.runtime_data for entry in hass.config_entries.async_loaded_entries(DOMAIN)]


def coordinator_of(hass: HomeAssistant, camera_folder: str) -> RevealCoordinator | None:
    """The account that a camera folder belongs to."""
    running = coordinators(hass)
    owner = next((c for c in running if camera_folder in c.folders.values()), None)
    return owner or next(iter(running), None)


class RevealCoordinator(DataUpdateCoordinator[dict[str, dict[str, Any]]]):
    """One Reveal account: `data` holds its cameras by camera id."""

    def __init__(self, hass: HomeAssistant, api: RevealApi, entry: RevealConfigEntry) -> None:
        self.api = api
        self.entry = entry
        self.options: dict[str, Any] = {**entry.data, **entry.options}
        super().__init__(
            hass,
            logger=_LOGGER,
            name=DOMAIN,
            config_entry=entry,
            update_interval=timedelta(
                minutes=int(self.options.get(CONF_SCAN_INTERVAL, UPDATE_INTERVAL_MINUTES))
            ),
        )
        # The key has carried this name since the archive index was redesigned.
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}.archive_v3"
        )
        # Ordered oldest-first. Keys are "<media id>:photo"; plain ids are from
        # releases before 0.9 and mean the same.
        self.seen: dict[str, None] = {}
        self._known_cameras: set[str] = set()
        # Camera id -> archive folder. It stays when the camera is renamed, and
        # with it the settings, counters and reference photos of that camera.
        self.folders: dict[str, str] = {}
        self._cameras: list[dict[str, Any]] = []
        self._failing: set[str] = set()
        # Cameras of which every photo that Reveal has was looked through once,
        # and those for which that is still to be done.
        self._complete: set[str] = set()
        self._look_back: set[str] = set()
        self._look_back_task: asyncio.Task[None] | None = None
        # How many older photos were found so far, while looking for them.
        self.older_found: int | None = None
        self._tell = False
        self._started = False
        self._usable = False
        self._archive_task: asyncio.Task[None] | None = None
        self._tasks: set[asyncio.Task[Any]] = set()
        self.backlog_days = DEFAULT_BACKLOG_DAYS

        self.model: LocalModel | None = None
        if classifier_mode(self.options) == CLASSIFIER_BUILT_IN:
            self.model = async_get_model(hass)
        self.classifier = MediaClassifier(hass, self.options, self.model)
        self.alerts = AlertPolicy(hass, self.options)
        self.stats = TactacamStats(hass, entry.entry_id)
        self.health = ClassifierHealth(hass, self.classifier.url, self.classifier.token)
        self.classifier.server_online = lambda: self.health.online
        self.classifier.on_server_result = self.health.async_server_result
        self.classifier.on_ai_result = self._async_ai_result
        self.review = ReviewQueue(hass, self)
        self.sorter = PhotoSorter(hass, self)
        self.videos = VideoManager(hass, self)

    # ------------------------------------------------------------ life cycle

    @callback
    def async_background(self, work: Coroutine[Any, Any, None], name: str) -> asyncio.Task[None]:
        """Run something that ends with this entry and does not hold up start-up."""
        task = self.entry.async_create_background_task(self.hass, work, name)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def _async_setup(self) -> None:
        """Load everything stored, before anything new is looked at."""
        stored = await self._store.async_load() or {}
        self.seen = dict.fromkeys(stored.get("seen", []))
        self._known_cameras = set(stored.get("cameras", []))
        self.folders = dict(stored.get("folders", {}))
        self._complete = set(stored.get("complete", []))
        self._look_back = set(stored.get("look_back", []))
        await self.stats.async_load()
        self.alerts.last_sent = self.stats.last_alerts
        await self.review.async_load()
        await self.sorter.async_load()
        await self.videos.async_load()

    async def async_start(self) -> None:
        """Start everything that runs on its own."""
        _, root = archive_location(self.hass)
        await self.hass.async_add_executor_job(remove_leftovers, root)
        await self.review.async_refresh()
        self.health.async_start()
        self.entry.async_on_unload(self.health.async_add_listener(self._async_classifier_changed))
        if self.health.enabled:
            self.async_background(self.health.async_check(), "Check the classifier server")
        if self.model:
            self.model.async_use(self.entry.entry_id)
            self.entry.async_on_unload(
                self.model.async_add_listener(self._async_classifier_changed)
            )
        self.videos.async_start()
        self.entry.async_on_unload(
            async_track_time_change(
                self.hass, self._async_daily_cleanup, hour=3, minute=30, second=0
            )
        )
        # The day's and the month's counters start again.
        self.entry.async_on_unload(
            async_track_time_change(self.hass, self.stats.async_notify, hour=0, minute=0, second=1)
        )
        # Not earlier: automations and AI Task entities must be there to
        # deal with the photos that arrived during a restart.
        self.entry.async_on_unload(async_at_started(self.hass, self._async_started))

    @callback
    def _async_started(self, _hass: HomeAssistant) -> None:
        self._started = True
        self.alerts.async_check_phones()
        self._async_archive_soon()

    async def async_stop(self) -> None:
        """Stop all work and write down where it stopped."""
        self.health.async_stop()
        self.alerts.async_stop()
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if self.model:
            await self.model.async_release(self.entry.entry_id)
        await self._async_save()
        await self.stats.async_save()
        await self.review.async_save()
        await self.sorter.async_save()
        await self.videos.async_save()

    async def _async_save(self) -> None:
        # The end of the list survives: ids that Reveal still lists are moved
        # there with every poll.
        await self._store.async_save(
            {
                "seen": list(self.seen)[-SEEN_LIMIT:],
                "cameras": sorted(self._known_cameras),
                "folders": self.folders,
                "complete": sorted(self._complete),
                "look_back": sorted(self._look_back),
            }
        )

    @callback
    def _async_ai_result(self, ok: bool, error: str | None) -> None:
        self.health.async_ai_result(ok, error)
        if ok:
            self.stats.async_count_ai_call()

    @callback
    def _async_classifier_changed(self) -> None:
        """The model became ready or the server came back: go on with what waits."""
        usable = bool(self.model.ready if self.model else self.health.online)
        if usable and not self._usable and self._started:
            self.sorter.waiting.all_due()
            self.videos.waiting.all_due()
            self.sorter.async_work()
            self.videos.async_sync()
        self._usable = usable

    # --------------------------------------------------------------- cameras

    def _assign_folders(self, cameras: list[dict[str, Any]]) -> bool:
        """Give every new camera an archive folder of its own."""
        new = [c for c in cameras if str(c["cameraId"]) not in self.folders]
        for camera in new:
            camera_id = str(camera["cameraId"])
            folder = safe_name(camera.get("name") or camera_id)
            if folder in {*self.foreign_folders(), *self.folders.values()}:
                folder = f"{folder}_{camera_id[-4:]}"
            self.folders[camera_id] = folder
        return bool(new)

    def camera_title(self, folder: str) -> str:
        """The current name of the camera that a folder belongs to."""
        for camera_id, own in self.folders.items():
            if own == folder and (camera := (self.data or {}).get(camera_id)):
                return camera["camera"].get("name") or folder.replace("_", " ")
        return folder.replace("_", " ")

    def classifies(self, folder: str) -> bool:
        """Whether classification is on for a camera."""
        camera = (self.options.get(CONF_CAMERAS) or {}).get(folder) or {}
        return camera.get(CONF_CAMERA_CLASSIFY, True)

    def foreign_folders(self) -> set[str]:
        """Archive folders of other accounts, which are none of our business."""
        others = (c for c in coordinators(self.hass) if c is not self)
        return {folder for c in others for folder in c.folders.values()} - set(
            self.folders.values()
        )

    def own_folders(self, *, classified: bool = False) -> list[str]:
        """This account's camera folders, also those of cameras it no longer has."""
        # The review queue lists the archive, without the folders of others.
        known = {*self.folders.values(), *self.review.camera_folders}
        return sorted(folder for folder in known if not classified or self.classifies(folder))

    # --------------------------------------------------------------- polling

    async def _async_update_data(self) -> dict[str, dict[str, Any]]:
        try:
            cameras = await self.api.async_cameras()
        except RevealAuthenticationError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except RevealError as err:
            raise UpdateFailed(f"Unable to update Reveal cameras: {err}") from err
        if self.seen and not self._known_cameras:
            # Store from before 0.9: every current camera was already synced.
            self._known_cameras = {str(c["cameraId"]) for c in cameras}
        if self._assign_folders(cameras):
            await self._async_save()
        self._cameras = cameras
        previous = self.data or {}
        if self._started:
            self._async_archive_soon()
        return {
            camera_id: {"camera": camera, "photo": previous.get(camera_id, {}).get("photo")}
            for camera in cameras
            if (camera_id := str(camera["cameraId"]))
        }

    @callback
    def _async_archive_soon(self) -> None:
        """Fetch photos in the background: downloads can be slow, and nothing
        in Home Assistant should have to wait for them."""
        if self._archive_task is None or self._archive_task.done():
            self._archive_task = self.async_background(
                self._async_archive(self._cameras), "Archive Reveal photos"
            )

    async def _async_archive(self, cameras: list[dict[str, Any]]) -> None:
        for camera in cameras:
            name = camera.get("name") or camera["cameraId"]
            try:
                await self._async_archive_camera(camera)
            except RevealError as err:
                # Once per outage is enough.
                log = _LOGGER.debug if name in self._failing else _LOGGER.warning
                log("Unable to fetch the photos of %s: %s", name, err)
                self._failing.add(name)
            except Exception:  # One odd camera must not stop the others.
                _LOGGER.exception("Unable to archive the photos of %s", name)
            else:
                self._failing.discard(name)
        self.sorter.async_work()
        self.videos.async_sync()
        if self._look_back and (self._look_back_task is None or self._look_back_task.done()):
            # On its own: years of photos take a while, and new ones must not wait.
            self._look_back_task = self.async_background(
                self._async_look_back(cameras), "Archive older Reveal photos"
            )

    async def _async_archive_camera(self, camera: dict[str, Any]) -> None:
        camera_id = str(camera["cameraId"])
        first_sync = camera_id not in self._known_cameras
        items = await self.api.async_recent_media(camera_id, PAGE_SIZE)
        latest = next((item for item in items if item.get("photoUrl")), None)
        if latest and camera_id in self.data and self.data[camera_id]["photo"] != latest:
            self.data[camera_id]["photo"] = latest
            self.async_update_listeners()
        if not self.options.get(CONF_DOWNLOAD_PHOTOS, True):
            return  # Not marked as seen, so turning it on later fills the gap.
        everything = len(items) < PAGE_SIZE
        if not first_sync and not any(self._is_seen(_media_id(item)) for item in items):
            items += await self._async_missed(camera, items)
        saved = 0
        known = first_sync
        # Newest first, so that the latest visitor is known soonest.
        for item in items:
            known = known or self._is_seen(_media_id(item))
            saved += await self._async_archive_photo(camera, item, first_sync, known)
        for item in reversed(items):  # Listed ids are the last to be forgotten.
            if (key := f"{_media_id(item)}:photo") in self.seen:
                self.seen[key] = self.seen.pop(key)
        if everything:
            self._complete.add(camera_id)
        if first_sync:
            self._known_cameras.add(camera_id)
            if not everything:
                self._look_back.add(camera_id)
            _LOGGER.info("Archived %s photos of %s", saved, camera.get("name") or camera_id)
        if saved or first_sync:
            await self._async_save()

    async def _async_missed(
        self, camera: dict[str, Any], newest: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """New photos beyond the first page, after an outage."""
        missed: list[dict[str, Any]] = []
        async for batch in self._async_pages(str(camera["cameraId"]), newest, CATCH_UP_PAGES):
            missed += batch
            if any(self._is_seen(_media_id(item)) for item in batch):
                return missed
        if len(newest) >= PAGE_SIZE:
            _LOGGER.warning(
                "Reveal has more new photos of %s than it listed; the older ones of them may"
                " be missing in the archive",
                camera.get("name") or camera["cameraId"],
            )
        return missed

    async def _async_pages(
        self, camera_id: str, newest: list[dict[str, Any]], pages: int
    ) -> AsyncGenerator[list[dict[str, Any]]]:
        """The pages after the first one, without what was already listed.

        Nothing is known about how far back Reveal goes, so an error it will not
        get over and a page with nothing new are both taken as the end.
        """
        ids = {_media_id(item) for item in newest}
        batch = newest
        for page in range(1, pages):
            if len(batch) < PAGE_SIZE:
                return
            try:
                batch = await self.api.async_recent_media(camera_id, PAGE_SIZE, page)
            except RevealRefusedError as err:
                _LOGGER.info("Reveal gave no older photos (page %s): %s", page, err)
                return
            new = [item for item in batch if _media_id(item) not in ids]
            if not new:
                return
            ids |= {_media_id(item) for item in new}
            yield new

    # ---------------------------------------------------------- older photos

    @property
    def older_possible(self) -> bool:
        """Whether Reveal may have photos that were never looked for."""
        return (
            self.options.get(CONF_DOWNLOAD_PHOTOS, True)
            and self.older_found is None
            and not self._look_back
            and any(str(camera["cameraId"]) not in self._complete for camera in self._cameras)
        )

    @callback
    def async_fetch_older(self) -> None:
        """Archive the photos that Reveal has from before the first sync, too."""
        if not self.options.get(CONF_DOWNLOAD_PHOTOS, True):
            raise ValueError("Downloading photos is turned off in the integration's options")
        if self._look_back:
            raise ValueError("Older photos are already being fetched")
        self._look_back = {str(camera["cameraId"]) for camera in self._cameras}
        self._tell = True
        self._async_archive_soon()

    async def _async_look_back(self, cameras: list[dict[str, Any]]) -> None:
        """Go through everything that Reveal lists, and archive it quietly."""
        self.older_found = self.older_found or 0
        try:
            for camera in cameras:
                camera_id = str(camera["cameraId"])
                if camera_id not in self._look_back:
                    continue
                newest = await self.api.async_recent_media(camera_id, PAGE_SIZE)
                async for batch in self._async_pages(camera_id, newest, ALL_PAGES):
                    for item in batch:
                        self.older_found += await self._async_archive_photo(
                            camera, item, True, True
                        )
                        self.sorter.async_changed()
                    await self._async_save()
                self._look_back.discard(camera_id)
                self._complete.add(camera_id)
                await self._async_save()
        except RevealError as err:  # The next poll goes on with it.
            _LOGGER.debug("Unable to fetch older photos: %s", err)
            return
        found, self.older_found = self.older_found, None
        self.sorter.async_changed()
        _LOGGER.info("Archived %s older Reveal photos", found)
        if self._tell:
            self._tell = False
            persistent_notification.async_create(
                self.hass,
                f"{found} older photos are now in the archive."
                if found
                else "Reveal gave no older photos than those in the archive.",
                title="Older trail camera photos",
                notification_id="tactacam_reveal_older_photos",
            )

    def _is_seen(self, media_id: str) -> bool:
        return f"{media_id}:photo" in self.seen or media_id in self.seen

    async def _async_archive_photo(
        self, camera: dict[str, Any], item: dict[str, Any], quiet: bool, known_since: bool
    ) -> bool:
        """Archive one photo once. Returns whether it was new.

        A quiet one is not announced and stays unsorted. So does an old one when
        newer ones are known already (`known_since`): it is not news, but turned
        up because others were deleted in the Reveal app, for example.
        """
        media_id = _media_id(item)
        url = item.get("photoUrl")
        if not media_id or not url or self._is_seen(media_id):
            return False
        captured = _capture_timestamp(item)
        folder = self.folders[str(camera["cameraId"])]
        relative = f"{folder}/{safe_name(captured)}_{safe_name(media_id)}{PHOTO}"
        taken = taken_at(relative)
        quiet = quiet or (known_since and not is_fresh(taken))
        source_id, root = archive_location(self.hass)
        try:
            found = await self.hass.async_add_executor_job(locate_relative, root, relative)
            if found is None:
                content = await self.api.async_image(url)
                await self.hass.async_add_executor_job(write_atomic, root / relative, content)
            elif folder_of(found):
                quiet = True  # Archived and sorted before: no news.
        except (RevealError, OSError) as err:
            _LOGGER.warning("Unable to archive the photo %s: %s", media_id, err)
            return False
        self.seen[f"{media_id}:photo"] = None
        if quiet:
            return True
        camera_name = camera.get("name") or str(camera["cameraId"])
        event_data = {
            "camera_id": str(camera["cameraId"]),
            "camera_name": camera_name,
            "media_type": "photo",
            "captured_at": captured,
            "taken": with_zone(taken),
            "local_path": str(root / relative),
            "media_content_id": f"media-source://media_source/{source_id}/{DOMAIN}/{relative}",
            "photo_id": media_id,
            "hd_photo": bool(item.get("hdPhoto")),
        }
        self.hass.bus.async_fire(EVENT_NEW_MEDIA, event_data)
        if self.sorter.wanted(folder):
            self.sorter.async_add(relative, event_data)
            self.sorter.async_work()
        elif is_fresh(taken):
            self.videos.async_consider(relative, event_data)
        if self.options.get(CONF_PERSISTENT_NOTIFICATIONS, False):
            persistent_notification.async_create(
                self.hass,
                f"New photo from {camera_name}",
                title="Tactacam Reveal",
                notification_id=f"tactacam_reveal_{media_id}_photo",
            )
        return True

    async def _async_daily_cleanup(self, _now: Any = None) -> None:
        _, root = archive_location(self.hass)
        await self.hass.async_add_executor_job(clean_thumbnails, thumbnail_folder(self.hass), root)
        days = int(self.options.get(CONF_FALSE_POSITIVE_RETENTION_DAYS, 0) or 0)
        if days <= 0:
            return
        removed = await self.hass.async_add_executor_job(
            delete_old_false_positives,
            root,
            days,
            dt_util.now().date().isoformat(),
            self.foreign_folders(),
        )
        if removed:
            _LOGGER.info("Deleted %s empty Reveal photos older than %s days", removed, days)

    def media_id(self, relative: str) -> str:
        """Media-source ID of an archived file."""
        return media_id_for(self.hass, relative)

    async def async_remove_stores(self) -> None:
        """Delete everything stored about this account, but not its photos."""
        await self._store.async_remove()
        await self.stats.async_remove()
        await self.review.async_remove()
        await self.sorter.async_remove()
        await self.videos.async_remove()


def _media_id(item: dict[str, Any]) -> str:
    return str(item.get("photoId") or item.get("id") or "")


def _capture_timestamp(item: dict[str, Any]) -> str:
    """Capture time for the file name."""
    for key in (
        "createdAt",
        "dateCreated",
        "capturedAt",
        "captureDate",
        "created",
        "date",
        "timestamp",
    ):
        if item.get(key):
            return str(item[key]).replace(":", "-")
    # Reveal's file names and ids contain MMDDYYYYHHMMSS, for example
    # 08012026133115. This is reliable even when the JSON omits a date.
    for name in (Path(urlparse(item["photoUrl"]).path).name, _media_id(item)):
        match = re.search(r"-(\d{14})-", name)
        if match and (taken := reveal_time(match.group(1))):
            return taken.strftime("%Y-%m-%d_%H-%M-%S")
    return "undated"
