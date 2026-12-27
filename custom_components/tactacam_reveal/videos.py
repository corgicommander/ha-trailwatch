"""Reveal videos: download uploaded clips, pair them with their photo, classify
them, and request clips one at a time.

Reveal cameras record video but only upload a still (file names with "-V-").
The clip is uploaded when someone requests it, and Reveal handles one request
at a time: a request sent while another is outstanding is refused. Requests
therefore wait in a queue; the next is sent once the previous clip arrived or
timed out.
"""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Callable
from datetime import datetime, timedelta
from functools import partial
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

from homeassistant.components import persistent_notification
from homeassistant.components.ffmpeg import get_ffmpeg_manager
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .api import RevealError, RevealRefusedError
from .archive import (
    FRAMES_FOLDER,
    SAME_CLIP,
    VIDEO,
    archive_location,
    camera_of,
    capture_time,
    captured_text,
    clip_number,
    exclusive,
    find_copies,
    find_still,
    folder_of,
    locate_media,
    locate_relative,
    move_to_category,
    pair_clips,
    photo_of,
    remove_copies,
    reunite_clips,
    reveal_time,
    safe_name,
    shrink,
    thumbnail_folder,
    video_of,
    with_zone,
    write_atomic,
)
from .classifier import Classification, NotClassifiedError, NotReadyError, RefusedError
from .const import (
    CONF_AUTO_REQUEST_VIDEOS,
    CONF_DOWNLOAD_VIDEOS,
    CONF_PERSISTENT_NOTIFICATIONS,
    CONF_VIDEO_REQUEST_LABELS,
    DOMAIN,
    EVENT_NEW_MEDIA,
    VIDEO_POLL_SECONDS,
    VIDEO_QUEUE_LIMIT,
    VIDEO_QUEUE_MAX_AGE_HOURS,
    VIDEO_REFUSED_LIMIT,
    VIDEO_REFUSED_WAIT_MINUTES,
    VIDEO_REQUEST_TIMEOUT_MINUTES,
)
from .labels import FALSE_POSITIVES, REFERENCE, UNCERTAIN, category_folder, labels_of
from .waiting import WaitingList

if TYPE_CHECKING:
    from .coordinator import RevealCoordinator

_LOGGER = logging.getLogger(__name__)

ISSUE_COPIES = "videos_stored_twice"
SEEN_LIMIT = 5000
BACKFILL_PAGES = 50
# Width of the frame that an alert shows.
FRAME_SIZE = 1280
# What a classification says about the place of a photo.
_WHERE = ("category", "labels", "relative", "media_content_id", "image_url")


class VideoManager:
    """Video downloads, pairing, classification and the request queue."""

    def __init__(self, hass: HomeAssistant, coordinator: RevealCoordinator) -> None:
        self.hass = hass
        self.coordinator = coordinator
        options = coordinator.options
        self.enabled = options.get(CONF_DOWNLOAD_VIDEOS, True)
        self.auto_request = bool(options.get(CONF_AUTO_REQUEST_VIDEOS, False))
        self.request_labels = coordinator.alerts.labels(options.get(CONF_VIDEO_REQUEST_LABELS))
        self._store: Store[dict[str, Any]] = Store(
            hass, 1, f"{DOMAIN}.{coordinator.entry.entry_id}.videos"
        )
        self._seen: dict[str, None] = {}
        self._synced = False
        self._reunited = False
        self.queue: list[dict[str, Any]] = []
        self.pending: dict[str, Any] | None = None
        self.last_result: str | None = None
        self.waiting = WaitingList()
        # Clips, by id, that could not be archived yet: the download failed, or their
        # photo is still to come.
        self._late = WaitingList()
        self._not_before: datetime | None = None
        self._sync: asyncio.Future[None] | None = None
        self._again = False
        self._work: asyncio.Future[None] | None = None
        self._listeners: list[Callable[[], None]] = []

    # ----------------------------------------------------------------- setup

    async def async_load(self) -> None:
        """Read the queue and which clips are known."""
        stored = await self._store.async_load() or {}
        self._seen = dict.fromkeys(stored.get("seen", []))
        self._synced = stored.get("synced", False)
        self._reunited = stored.get("reunited", False)
        self.queue = stored.get("queue", [])
        if not (self.enabled and self.auto_request):  # Only keep what a person asked for.
            self.queue = [item for item in self.queue if item.get("by_hand")]
        self.pending = stored.get("pending")
        self.waiting.load(stored.get("waiting"))
        self._late.load(stored.get("late"))

    @callback
    def async_start(self) -> None:
        """Look for a requested clip every minute."""
        self.coordinator.entry.async_on_unload(
            async_track_time_interval(
                self.hass, self._async_tick, timedelta(seconds=VIDEO_POLL_SECONDS)
            )
        )

    async def async_save(self) -> None:
        """Write now."""
        await self._store.async_save(self._data())

    async def async_remove(self) -> None:
        """Delete the stored queue."""
        await self._store.async_remove()

    @callback
    def async_add_listener(self, listener: Callable[[], None]) -> CALLBACK_TYPE:
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    def _changed(self) -> None:
        self._store.async_delay_save(self._data, 2)
        for listener in list(self._listeners):
            listener()

    def _data(self) -> dict[str, Any]:
        return {
            "seen": list(self._seen)[-SEEN_LIMIT:],
            "synced": self._synced,
            "reunited": self._reunited,
            "queue": self.queue,
            "pending": self.pending,
            "waiting": self.waiting.dump(),
            "late": self._late.dump(),
        }

    # ------------------------------------------------------------------ sync

    @callback
    def async_sync(self) -> None:
        """Fetch and classify new clips in the background.

        Not part of the photo poll: a clip can take minutes, and new photos
        should not have to wait for it.
        """
        if self._sync and not self._sync.done():
            self._again = True
            return
        self._sync = self.coordinator.async_background(self._async_sync(), "Sync Reveal videos")

    async def async_settle(self, timeout: float) -> None:
        """Wait a moment for a sync in progress."""
        if self._sync and not self._sync.done():
            await asyncio.wait({self._sync}, timeout=timeout)

    @callback
    def _async_tick(self, _now: datetime | None = None) -> None:
        # Photos and clips that wait for another try do not wait for Reveal as well.
        self.coordinator.sorter.async_work()
        if self.pending or self.queue:
            self.async_sync()
        else:
            self.async_work()

    async def _async_sync(self) -> None:
        if not self._reunited:
            await self._async_reunite()
        while True:
            self._again = False
            if self.enabled and not self._synced:
                await self._async_fetch_all()
            elif self.enabled or self.pending:
                await self._async_fetch(size=50 if self.enabled else 10)
            await self._async_pump()
            self.async_work()
            if not self._again:
                return

    async def _async_fetch_all(self) -> None:
        """Go through all clips: at first, quietly, and for those that are late."""
        videos: list[dict[str, Any]] = []
        try:
            for page in range(BACKFILL_PAGES):
                batch = await self.coordinator.api.async_videos(page=page, size=100)
                videos.extend(batch)
                if len(batch) < 100:
                    break
        except RevealError as err:  # Reveal hiccups: try again next time.
            _LOGGER.debug("Unable to list all Reveal videos: %s", err)
            return
        for video in reversed(videos):
            await self._async_handle(video, quiet=not self._synced)
        listed = {str(video.get("videoId")) for video in videos}
        for item in self._late.due():
            if item["relative"] not in listed:  # Deleted in the Reveal app.
                self._late.done(item)
        if not self._synced:
            _LOGGER.info("Looked through %s earlier Reveal videos", len(videos))
        self._synced = True
        self._changed()

    async def async_pair(self) -> None:
        """Older photos have arrived: some clips were stored alone without them."""
        _, root = archive_location(self.hass)
        review = self.coordinator.review
        pairs = await self.hass.async_add_executor_job(
            pair_clips, root, self.coordinator.own_folders(), review.sorted_by_hand
        )
        for frame, photo in pairs:
            review.async_paired(frame, photo)
        if pairs:
            _LOGGER.info("Put %s Reveal videos next to their photos", len(pairs))
            await review.async_refresh()

    async def _async_reunite(self) -> None:
        """Once: deal with clips that a release before 1.1 left behind."""
        _, root = archive_location(self.hass)
        cameras = self.coordinator.own_folders()
        found = await self.hass.async_add_executor_job(reunite_clips, root, cameras)
        copies = await self.hass.async_add_executor_job(find_copies, root, cameras)
        names = {copy.name for copy in copies}
        for relative in found:
            # Nobody has looked at them. That is made up for where it costs nothing
            # and where a person has not decided already.
            free = self.coordinator.classifier.has_local
            wanted = self.coordinator.sorter.wanted(camera_of(relative))
            decided = self.coordinator.review.perhaps_by_hand(photo_of(relative))
            if free and wanted and not decided and _name(relative) not in names:
                self.waiting.add(relative, live=False)
        self._reunited = True
        self._changed()
        if copies:  # Only reported: deleting files is up to the user.
            size = await self.hass.async_add_executor_job(_total_size, copies)
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                ISSUE_COPIES,
                is_fixable=True,
                is_persistent=True,
                severity=ir.IssueSeverity.WARNING,
                translation_key=ISSUE_COPIES,
                translation_placeholders={
                    "count": str(len(copies)),
                    "size": f"{max(size / 1e6, 1):.0f} MB",
                },
            )

    async def async_remove_copies(self) -> None:
        """The user wants the second copies of clips to go."""
        _, root = archive_location(self.hass)
        cameras = self.coordinator.own_folders()
        removed = await self.hass.async_add_executor_job(remove_copies, root, cameras)
        _LOGGER.info("Removed %s second copies of videos", removed)
        await self.coordinator.review.async_refresh()

    async def _async_fetch(self, size: int) -> None:
        try:
            videos = await self.coordinator.api.async_videos(size=size)
        except RevealError as err:  # Reveal hiccups: try again next time.
            _LOGGER.debug("Unable to list Reveal videos: %s", err)
            return
        for video in reversed(videos):
            await self._async_handle(video, quiet=False)
        late = {item["relative"] for item in self._late.due()}
        listed = {str(video.get("videoId")) for video in videos}
        if self.enabled and late - listed and not self.coordinator.photos_coming:
            await self._async_fetch_all()

    async def _async_handle(self, video: dict[str, Any], *, quiet: bool) -> None:
        """Archive one clip that Reveal lists, unless it is known."""
        video_id = str(video.get("videoId") or "")
        url = video.get("videoUrl")
        camera_id = str(video.get("cameraId") or "")
        camera = self.coordinator.folders.get(camera_id)
        if not video_id or not url or not camera or video_id in self._seen:
            return
        requested = self._requested(camera_id, video)
        if not self.enabled and not requested:
            return  # Not marked as seen, so turning downloads on fills the gap.
        if not self._late.is_due(video_id) and not requested:
            return
        quiet = self._late.items.get(video_id, {}).get("quiet", quiet)
        _, root = archive_location(self.hass)
        uploaded = reveal_time(str(video.get("videoTimestamp") or ""))
        now = dt_util.utcnow().isoformat()
        first_seen = self._late.items.get(video_id, {}).get("since", now)
        # Asked before looking for the photo, which may arrive during that.
        complete = self.coordinator.has_photos_of(camera_id, datetime.fromisoformat(first_seen))
        still, archived = await self.hass.async_add_executor_job(
            find_still, root, camera, video_id, uploaded
        )
        if requested and (
            photo := await self.hass.async_add_executor_job(locate_relative, root, requested)
        ):
            # Not another one with the same number, which may have its clip already.
            still = photo
            archived = await self.hass.async_add_executor_job(_has_clip, root, still)
        taken = _taken(still)
        # Long after its photo it may be another clip, as the numbers start again
        # with a new card. Only the content can tell.
        doubtful = bool(
            archived and not requested and taken and uploaded and uploaded - taken > SAME_CLIP
        )
        if archived and not doubtful and video_id not in self._late:
            self._mark_seen(video_id, requested, still)
            return
        # It stays on this list until it is dealt with, whatever comes in between: a
        # stop that finds the file stored, for example. Hence written down now.
        self._late.add(video_id, quiet=quiet, since=first_seen)
        self._changed()
        late = self._late.items[video_id]
        if not (still or requested or complete or self._late.is_old(late)):
            return  # Maybe its photo was not listed yet, or not downloaded.
        try:
            if archived and not doubtful:  # A restart came right after it was stored.
                relative = video_of(still)
            else:
                content = await self.coordinator.api.async_image(url)
                if doubtful:
                    clip = root / video_of(still)
                    if await self.hass.async_add_executor_job(_contains, clip, content):
                        self._mark_seen(video_id, None, still)
                        return
                    still = None
                if still is None:
                    stamp = uploaded.strftime("%Y-%m-%d_%H-%M-%S") if uploaded else "undated"
                    target = f"{camera}/{stamp}_{safe_name(video_id)}{VIDEO}"
                else:
                    target = video_of(still)
                relative = await self.hass.async_add_executor_job(
                    _store_clip, root, target, content
                )
        except (RevealError, OSError) as err:
            _LOGGER.warning("Unable to archive the Reveal video %s: %s", video_id, err)
            if self._late.failed(late, err):
                self._seen[video_id] = None
            self._changed()
            return
        await self._async_archived(video_id, camera_id, uploaded, relative, requested, quiet)

    async def _async_archived(
        self,
        video_id: str,
        camera_id: str,
        uploaded: datetime | None,
        relative: str,
        requested: str | None,
        quiet: bool,
    ) -> None:
        """A clip is in its place: have it looked at, and tell about it."""
        camera = camera_of(relative)
        name = self.coordinator.camera_title(camera)
        photo = photo_of(relative)
        event_data = {
            "camera_id": camera_id,
            "camera_name": name,
            "media_type": "video",
            "captured_at": uploaded.isoformat() if uploaded else None,
            "taken": with_zone(_taken(relative)),
            "local_path": str(archive_location(self.hass)[1] / relative),
            "media_content_id": self.coordinator.media_id(relative),
            "photo_id": video_id,
            "paired_photo": None if _stands_in(photo) else photo,
        }
        by_hand = bool(requested and self.pending.get("by_hand"))
        self._mark_seen(video_id, requested, photo)
        # Earlier clips are only looked at when that is free.
        if self.coordinator.sorter.wanted(camera) and (
            not quiet or self.coordinator.classifier.has_local
        ):
            self.waiting.add(relative, event=event_data, live=not quiet)
        # Written at once: after a restart it must not be fetched again.
        await self.async_save()
        if not quiet:
            self.hass.bus.async_fire(EVENT_NEW_MEDIA, event_data)
            if self.coordinator.options.get(CONF_PERSISTENT_NOTIFICATIONS, False):
                persistent_notification.async_create(
                    self.hass,
                    f"New video from {name}",
                    title="Tactacam Reveal",
                    notification_id=f"tactacam_reveal_{video_id}_video",
                )
        if by_hand:  # Whoever asked for it has probably left the page.
            await self.coordinator.alerts.async_video_ready(
                name, relative if _stands_in(photo) else photo
            )

    def _mark_seen(self, video_id: str, requested: str | None, still: str | None) -> None:
        self._seen[video_id] = None
        self._late.items.pop(video_id, None)
        if requested:
            self.pending = None
            self.last_result = f"The video of {_moment(still or requested)} has arrived"
        self._changed()

    def _requested(self, camera_id: str, video: dict[str, Any]) -> str | None:
        """The photo whose video we asked for, if this upload answers it."""
        pending = self.pending
        if not pending or pending.get("camera_id") != camera_id:
            return None
        created = video.get("createdTimestamp") or 0
        if created and created < pending.get("requested_at", 0) - 60_000:
            return None  # Uploaded before our request: someone else's.
        # Reveal stamps a requested clip with its upload time, not its capture
        # time, so the clip number is what ties it to the photo.
        video_number = clip_number(str(video.get("videoId") or ""))
        photo_number = clip_number(_name(pending["relative"]))
        if video_number and photo_number and video_number != photo_number:
            return None  # Another clip (requested in the Reveal app).
        return pending["relative"]

    # -------------------------------------------------------- classification

    def _due(self) -> list[dict[str, Any]]:
        """Clips to look at now: not before their photo, which comes first."""
        photos = self.coordinator.sorter.waiting
        return [item for item in self.waiting.due() if photo_of(item["relative"]) not in photos]

    @callback
    def async_work(self) -> None:
        """Classify what is due, unless that is already happening.

        On its own, because looking at a clip can take minutes.
        """
        if self._due() and (self._work is None or self._work.done()):
            self._work = self.coordinator.async_background(
                self._async_classify_waiting(), "Classify Reveal videos"
            )

    async def _async_classify_waiting(self) -> None:
        while due := self._due():
            # New clips before those of the first sync, and last what failed before.
            item = min(due, key=lambda item: (item["tries"], not item.get("live")))
            try:
                if self.coordinator.sorter.wanted(camera_of(item["relative"])):
                    await self._async_classify(item, fire_event=item.get("fire_event", True))
                self.waiting.done(item)
            except NotReadyError:
                for item in due:
                    self.waiting.too_early(item)
            except FileNotFoundError:  # Deleted meanwhile.
                self.waiting.done(item)
            except RefusedError as err:
                if self.waiting.refused(item, err):
                    await self._async_give_up(item)
            except Exception as err:
                expected = isinstance(err, NotClassifiedError)
                log = _LOGGER.warning if expected else _LOGGER.exception
                log("Unable to classify the clip %s: %s", item["relative"], err)
                if self.waiting.failed(item, err):
                    await self._async_give_up(item)
            finally:
                self._changed()

    async def async_classify_alone(self, relative: str) -> dict[str, Any]:
        """Classify an archived clip that has no photo. It gets a frame as its photo."""
        data = await self._async_classify({"relative": relative}, fire_event=False)
        if data is None:
            raise NotClassifiedError("there is no picture of the clip")
        return data

    async def async_look_again(self, relative: str, *, fire_event: bool) -> dict[str, Any]:
        """An archived photo was classified on its own: its clip has a say, too.

        Returns what that changed about the photo.
        """
        _, root = archive_location(self.hass)
        clip = video_of(relative)
        if not await self.hass.async_add_executor_job((root / clip).is_file):
            return {}
        try:
            data = await self._async_classify({"relative": clip}, fire_event=fire_event)
        except FileNotFoundError:  # Deleted meanwhile.
            return {}
        except Exception as err:  # Tried again later, and logged if it goes on.
            _LOGGER.debug("Unable to classify the clip %s now: %s", clip, err)
            self.waiting.add(clip, live=False, fire_event=fire_event)
            self._changed()
            return {}
        return {key: data[key] for key in _WHERE} if data else {}

    async def _async_classify(
        self, item: dict[str, Any], *, fire_event: bool = True
    ) -> dict[str, Any] | None:
        """Classify a clip; it can move its photo to a better folder."""
        classifier = self.coordinator.classifier
        _, root = archive_location(self.hass)
        for _ in range(3):
            relative = await self.hass.async_add_executor_job(
                locate_relative, root, item["relative"]
            )
            if relative is None:
                raise FileNotFoundError(item["relative"])
            try:
                local, problem = await classifier.async_local_clip(relative)
                break
            except FileNotFoundError:  # Its photo was sorted right now and took it along.
                continue
        else:
            raise NotClassifiedError("the clip is being moved")
        if isinstance(problem, NotReadyError):
            raise problem
        frame = None
        if local and local.get("frame_jpeg"):
            frame = base64.b64decode(local.pop("frame_jpeg"))
        elif classifier.has_ai:
            # Only the AI, or the server is down: let ffmpeg take a frame.
            frame = await async_frame(self.hass, root / relative)

        picture = None
        if frame:
            picture = f"{camera_of(relative)}/{FRAMES_FOLDER}/{Path(relative).stem}.jpg"
            await self.hass.async_add_executor_job(write_atomic, root / picture, frame)
        try:
            result = await classifier.async_decide_clip(local, problem, picture)
        finally:
            if picture:
                await self.hass.async_add_executor_job(_unlink, root / picture)
        return await self._async_publish(item, result, frame, fire_event=fire_event)

    async def _async_publish(
        self,
        item: dict[str, Any],
        result: Classification,
        frame: bytes | None,
        *,
        fire_event: bool = True,
    ) -> dict[str, Any] | None:
        """Combine the verdicts of clip and photo, sort both, and announce news."""
        coordinator = self.coordinator
        _, root = archive_location(self.hass)
        for _ in range(3):
            # Where both are now: a person may have sorted the photo meanwhile.
            photo = await self.hass.async_add_executor_job(
                _photo_for_clip, root, item["relative"], frame
            )
            if photo is None:
                return None  # Neither a photo nor a frame to show for it.
            arriving = folder_of(photo) is None and coordinator.archiving
            if photo in coordinator.sorter.waiting or arriving:
                # Once its clip has sorted it, nobody would look at it any more.
                raise NotReadyError("The photo comes first")
            current = folder_of(photo)
            before = labels_of(current)
            labels, target = self._combine(photo, result)
            if target is None:
                # Nobody has looked at the photo yet. That its clip is empty says nothing:
                # the animal may have left. The clip goes where the photo is sorted to.
                return None
            if target == current:
                break
            if item.get("live"):  # Written down, because a restart can come any moment.
                item["news"] = sorted(labels - before)
                self._changed()
            try:
                photo = await self.hass.async_add_executor_job(
                    partial(move_to_category, root, photo, target, follow=False)
                )
                break
            except FileNotFoundError:  # A person is sorting it this very moment.
                continue
        else:
            return None
        news = labels - before or labels.intersection(item.get("news", ()))
        data = coordinator.sorter.result_data(photo, result, item.get("event"))
        data.update(category=target, labels=sorted(labels), media_type="video")
        data["video_content_id"] = coordinator.media_id(video_of(photo))
        if news and frame and not _stands_in(photo):  # The photo does not show it.
            second = coordinator.classifier.frame_showing(result.local, news)
            if second is not None:  # Nor does the most telling frame.
                frame = await async_frame(self.hass, root / video_of(photo), second) or frame
            data["image_url"] = (
                await self._async_link_frame(video_of(photo), frame) or data["image_url"]
            )
        await coordinator.sorter.async_publish(
            data,
            new_labels=sorted(news),
            live=item.get("live", False) and bool(news),
            first=not before,
            decided=result.category != UNCERTAIN,
            fire_event=fire_event,
            why_not="nothing new in the video",
        )
        self.waiting.done(item)  # Right now, so that a restart does not announce it again.
        self._changed()
        await coordinator.review.async_refresh()
        return data

    def _combine(self, photo: str, result: Classification) -> tuple[set[str], str | None]:
        """What the photo and its clip show together, and the folder for that. None is
        for a photo that nobody has looked at yet."""
        current = folder_of(photo)
        known = labels_of(current)
        if current == REFERENCE or self.coordinator.review.sorted_by_hand(photo):
            return known, current  # A person decided; the clip only stays with its photo.
        if result.is_sighting:
            labels = known | set(result.labels)
            return labels, category_folder(labels)
        if current is None and _stands_in(photo):  # There is only the clip to go by.
            return known, result.category
        if current == FALSE_POSITIVES and result.category == UNCERTAIN:
            return known, UNCERTAIN  # Somebody should look at the clip.
        return known, current

    async def _async_link_frame(self, clip: str, frame: bytes) -> str | None:
        """Put a clip's telling frame where its small picture is, for the alert."""
        path = f"{camera_of(clip)}/{_name(clip)}"
        target = thumbnail_folder(self.hass) / f"{path}.jpg"
        try:
            await self.hass.async_add_executor_job(shrink, frame, target, FRAME_SIZE)
        except (OSError, ValueError) as err:
            _LOGGER.debug("Unable to use the frame of %s: %s", clip, err)
            return None
        return self.coordinator.sorter.link(f"/api/{DOMAIN}/thumbnail/{path}")

    async def _async_give_up(self, item: dict[str, Any]) -> None:
        """A clip nobody could classify goes to review, unless its photo is sorted."""
        result = Classification(
            category=UNCERTAIN, reason=f"The clip could not be classified: {item['error']}"
        )
        _, root = archive_location(self.hass)
        frame = None
        if _stands_in(photo_of(item["relative"])):  # Else there would be nothing to show.
            clip = await self.hass.async_add_executor_job(locate_media, root, item["relative"])
            frame = await async_frame(self.hass, clip) if clip else None
        try:
            await self._async_publish(item, result, frame)
        except (OSError, NotReadyError) as err:
            _LOGGER.debug("Unable to file %s: %s", item["relative"], err)

    # --------------------------------------------------------------- requests

    def wants_video(self, photo_name: str, data: dict[str, Any]) -> bool:
        """Should this newly classified photo's video be requested?"""
        if not (self.enabled and self.auto_request) or "-V-" not in photo_name:
            return False
        if not self.request_labels:
            return True  # Blank list: every video.
        labels = data.get("labels") or [data.get("category") or ""]
        return bool(self.request_labels.matching(labels, data.get("groups")))

    @callback
    def async_consider(self, relative: str, data: dict[str, Any]) -> None:
        """Queue a video request for a live photo if its animal is wanted.

        `data` has no labels when nobody looks at the photos of this camera.
        """
        if (
            data.get("photo_id")
            and not data.get("hd_photo")
            and self.wants_video(_name(relative), data)
        ):
            self.async_request(
                {
                    "photo_id": data["photo_id"],
                    "camera_id": data.get("camera_id"),
                    "relative": relative,
                    "labels": data.get("labels") or [],
                }
            )

    @callback
    def async_request(self, item: dict[str, Any], *, by_hand: bool = False) -> None:
        """Queue a video request. `item` holds photo_id, camera_id, relative
        (photo path) and labels. What a person asks for goes first."""
        photo_id = item["photo_id"]
        if self.pending and self.pending["photo_id"] == photo_id:
            self.pending["by_hand"] = by_hand or self.pending.get("by_hand", False)
            self._changed()
            return
        known = next((q for q in self.queue if q["photo_id"] == photo_id), None)
        if known and not by_hand:
            return
        if known:
            self.queue.remove(known)
        item = {**item, "queued_at": dt_util.utcnow().isoformat(), "by_hand": by_hand}
        self.queue.append(item)
        # Keep the newest requests when a busy day overflows the queue.
        automatic = [q for q in self.queue if not q.get("by_hand")]
        for old in automatic[: max(len(automatic) - VIDEO_QUEUE_LIMIT, 0)]:
            self.queue.remove(old)
        self.last_result = None
        self._changed()
        self.async_sync()

    def _next(self) -> dict[str, Any]:
        """The request to send next: what a person asked for goes first, and what
        was refused again and again goes last, so that it does not block the rest."""
        return min(
            self.queue,
            key=lambda item: (
                item.get("refused", 0) // (VIDEO_REFUSED_LIMIT // 2),
                not item.get("by_hand"),
            ),
        )

    async def _async_pump(self) -> None:
        """Send the next request when nothing is outstanding."""
        now = dt_util.utcnow()
        if self.pending:
            requested = datetime.fromisoformat(self.pending["requested_iso"])
            if now - requested < timedelta(minutes=VIDEO_REQUEST_TIMEOUT_MINUTES):
                return
            self.last_result = (
                f"The video of {_moment(self.pending['relative'])} did not arrive within"
                f" {VIDEO_REQUEST_TIMEOUT_MINUTES} minutes"
            )
            _LOGGER.warning("%s; moving on", self.last_result)
            self.pending = None
            self._changed()
        if self._not_before and now < self._not_before:
            return
        self._not_before = None
        _, root = archive_location(self.hass)
        cutoff = (now - timedelta(hours=VIDEO_QUEUE_MAX_AGE_HOURS)).isoformat()
        while self.queue:
            item = self._next()
            moment = _moment(item["relative"])
            if item["queued_at"] < cutoff:
                self.last_result = f"The video of {moment} waited too long and was given up"
            elif await self.hass.async_add_executor_job(_has_clip, root, item["relative"]):
                self.last_result = f"The video of {moment} had already arrived"
            else:
                await self._async_send_request(item, now)
                return
            self._drop(item)

    async def _async_send_request(self, item: dict[str, Any], now: datetime) -> None:
        moment = _moment(item["relative"])
        problem = None
        try:
            if await self.coordinator.api.async_request_video(item["photo_id"]):
                problem = "Reveal is busy with another video"
        except RevealRefusedError as err:
            problem = f"Reveal did not accept the video request ({err})"
        except RevealError as err:
            _LOGGER.debug("Unable to request the video of %s: %s", moment, err)
            return  # Network trouble: try again next minute.
        if problem:
            # Probably it is busy with a clip requested elsewhere, which takes minutes.
            self._not_before = now + timedelta(minutes=VIDEO_REFUSED_WAIT_MINUTES)
            item["refused"] = item.get("refused", 0) + 1
            self.last_result = f"{problem}; trying again in {VIDEO_REFUSED_WAIT_MINUTES} minutes"
            if item["refused"] >= VIDEO_REFUSED_LIMIT:
                self.last_result = f"The video of {moment} was given up: {problem}"
                _LOGGER.warning("%s", self.last_result)
                self._drop(item)
            self._changed()
            return
        self._drop(item)
        self.pending = {
            **item,
            "requested_iso": now.isoformat(),
            "requested_at": int(now.timestamp() * 1000),
        }
        self.last_result = f"The camera was asked for the video of {moment}"
        self._changed()

    def _drop(self, item: dict[str, Any]) -> None:
        if item in self.queue:
            self.queue.remove(item)
        self._changed()

    def state_of(self, photo_id: str | None) -> str:
        """requested | waiting | available, for the photo page."""
        if self.pending and self.pending.get("photo_id") == photo_id:
            return "requested"
        if any(item.get("photo_id") == photo_id for item in self.queue):
            return "waiting"
        return "available"


def _name(relative: str) -> str:
    return relative.rsplit("/", 1)[-1]


def _moment(relative: str) -> str:
    """How messages to people name a photo."""
    return captured_text(_name(relative)) or _name(relative)


def _taken(relative: str | None) -> datetime | None:
    return capture_time(_name(relative)) if relative else None


def _unlink(path: Path) -> None:
    path.unlink(missing_ok=True)


@exclusive
def _store_clip(root: Path, target: str, content: bytes) -> str:
    """Write a clip next to its photo, wherever that is by now."""
    photo = locate_relative(root, photo_of(target))
    if photo:
        target = video_of(photo)
    write_atomic(root / target, content)
    return target


def _total_size(paths: list[Path]) -> int:
    return sum(path.stat().st_size for path in paths)


def _has_clip(root: Path, relative: str) -> bool:
    photo = locate_media(root, relative)
    return photo is not None and photo.with_name(video_of(photo.name)).is_file()


def _contains(path: Path, content: bytes) -> bool:
    """Whether a file has exactly this content."""
    return path.is_file() and path.stat().st_size == len(content) and path.read_bytes() == content


@exclusive
def _photo_for_clip(root: Path, clip: str, frame: bytes | None) -> str | None:
    """The photo to show for a clip, with both in the same folder.

    A clip without a photo gets the given frame as one, so that it shows up in
    the gallery, the review screen and alerts.
    """
    clip = locate_relative(root, clip) or clip
    photo = locate_relative(root, photo_of(clip))
    if photo is None:
        if frame is None or not (root / clip).is_file():
            return None
        photo = photo_of(clip)
        write_atomic(root / photo, frame)
    elif video_of(photo) != clip and (root / clip).is_file():
        (root / clip).replace(root / video_of(photo))
    return photo


def _stands_in(photo: str) -> bool:
    """Whether a photo is a frame of its clip: Reveal marks the photos with a clip."""
    return "-V-" not in _name(photo)


async def async_frame(hass: HomeAssistant, clip: Path, second: float | None = None) -> bytes | None:
    """A JPEG from inside a clip, taken by ffmpeg."""
    # Clips are 10-20 s; some are much shorter.
    for seconds in (5, 1, 0) if second is None else (second,):
        try:
            process = await asyncio.create_subprocess_exec(
                get_ffmpeg_manager(hass).binary,
                *("-nostdin", "-loglevel", "error", "-ss", str(seconds), "-i", str(clip)),
                *("-frames:v", "1", "-f", "image2pipe", "-c:v", "mjpeg", "-q:v", "2", "-"),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
        except OSError as err:
            _LOGGER.warning("ffmpeg is not available: %s", err)
            return None
        try:
            async with asyncio.timeout(60):
                picture, _ = await process.communicate()
        except TimeoutError:
            process.kill()
            return None
        if picture:
            return picture
    _LOGGER.warning("Unable to take a picture from %s", clip.name)
    return None
