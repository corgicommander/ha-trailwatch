"""Classify archived photos, sort them into folders, and announce the result."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable
from datetime import datetime, timedelta
from functools import partial
import logging
from typing import TYPE_CHECKING, Any

from homeassistant.components import persistent_notification
from homeassistant.components.http.auth import async_sign_path
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.network import NoURLAvailableError, get_url
from homeassistant.helpers.storage import Store

from .alerts import is_fresh
from .archive import (
    PHOTO,
    VIDEO,
    archive_location,
    camera_of,
    capture_time,
    find_photos,
    folder_of,
    locate_relative,
    media_id_for,
    media_url_path,
    move_to_category,
    with_zone,
)
from .classifier import Classification, NotClassifiedError, NotReadyError, RefusedError
from .const import CONF_AUTO_CLASSIFY, DOMAIN, EVENT_MEDIA_CLASSIFIED, NOTIFICATION_LINK_DAYS
from .labels import LEGACY_FOLDERS, UNCERTAIN, pretty_category
from .waiting import WaitingList

if TYPE_CHECKING:
    from .coordinator import RevealCoordinator

_LOGGER = logging.getLogger(__name__)

# New photos looked at side by side: some may be waiting for the AI.
_AT_ONCE = 4
# A backlog run gives up when nothing can be classified any more.
_MAX_FAILURES_IN_A_ROW = 5
# How often and how long a run waits for a model that is being set up or recovers:
# a quarter of an hour in all.
_WAITS = 180
_WAIT_SECONDS = 5


class PhotoSorter:
    """Classifies new photos as they arrive, and the archive on request."""

    def __init__(self, hass: HomeAssistant, coordinator: RevealCoordinator) -> None:
        self.hass = hass
        self.coordinator = coordinator
        self.enabled = coordinator.options.get(CONF_AUTO_CLASSIFY, True)
        self.waiting = WaitingList()
        # Names of the photos that are being looked at.
        self.busy: set[str] = set()
        self._store: Store[dict[str, Any]] = Store(
            hass, 1, f"{DOMAIN}.{coordinator.entry.entry_id}.waiting"
        )
        self._work: asyncio.Future[None] | None = None
        self.batch_running = False
        self._batch_stop = False
        self.batch_total = 0
        self.batch_done = 0
        self._listeners: list[Callable[[], None]] = []

    async def async_load(self) -> None:
        """Read what was waiting before a restart."""
        self.waiting.load((await self._store.async_load() or {}).get("photos"))

    async def async_save(self) -> None:
        """Write the waiting list now."""
        await self._store.async_save(self._data())

    async def async_remove(self) -> None:
        """Delete the stored waiting list."""
        await self._store.async_remove()

    def _data(self) -> dict[str, Any]:
        return {"photos": self.waiting.dump()}

    @callback
    def async_add_listener(self, listener: Callable[[], None]) -> CALLBACK_TYPE:
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    @callback
    def async_changed(self) -> None:
        """Let the progress sensor read again."""
        for listener in list(self._listeners):
            listener()

    # ------------------------------------------------------------ new photos

    def wanted(self, camera: str) -> bool:
        """Whether new photos and clips of a camera are classified by themselves."""
        coordinator = self.coordinator
        return self.enabled and coordinator.classifier.enabled and coordinator.classifies(camera)

    @callback
    def async_add(self, relative: str, event_data: dict[str, Any]) -> None:
        """A new photo to classify as soon as possible."""
        self.waiting.add(relative, event=event_data)
        self._store.async_delay_save(self._data, 1)
        self.async_changed()

    @callback
    def async_work(self) -> None:
        """Classify what is due, unless that is already happening."""
        if (self._work is None or self._work.done()) and self.waiting.due():
            self._work = self.coordinator.async_background(
                self._async_work(), "Classify Reveal photos"
            )

    async def _async_work(self) -> None:
        while due := self.waiting.due():
            # Newest first: after an outage the latest visitor is the news. But one
            # that takes the model down must not keep all others from being seen. The
            # rest of the queue is read again after each, for later arrivals.
            due.sort(key=lambda item: (-item["tries"], str(taken_at(item["relative"]))))
            await asyncio.gather(*(self._async_try(item) for item in due[-_AT_ONCE:]))
            self._store.async_delay_save(self._data, 1)
            self.async_changed()
        self.coordinator.videos.async_work()  # Clips that came with these photos.

    async def _async_try(self, item: dict[str, Any]) -> None:
        _, root = archive_location(self.hass)
        try:
            relative = await self.hass.async_add_executor_job(
                locate_relative, root, item["relative"]
            )
            folder = folder_of(relative) if relative else None
            if relative is None or not self.wanted(camera_of(relative)):
                pass  # Deleted, or nobody wants to know any more.
            elif folder in (None, *LEGACY_FOLDERS):
                await self.async_classify(relative, item.get("event"), item=item)
            elif item.get("verdict", {}).get("category") == folder:
                # A restart came between sorting it and telling about it.
                verdict = Classification(**item["verdict"])
                await self._async_announce(relative, verdict, item.get("event"), live=True)
            self.waiting.done(item)
        except NotReadyError:
            self.waiting.too_early(item)
        except FileNotFoundError:  # Somebody sorted or deleted it meanwhile.
            self.waiting.done(item)
        except RefusedError as err:
            if self.waiting.refused(item, err):
                await self._async_give_up(item)
        except Exception as err:
            expected = isinstance(err, NotClassifiedError)
            log = _LOGGER.warning if expected else _LOGGER.exception
            log("Unable to classify %s: %s", item["relative"], err)
            if self.waiting.failed(item, err):
                await self._async_give_up(item)

    async def _async_give_up(self, item: dict[str, Any]) -> None:
        """Nobody could look at it for a day: leave it to a person."""
        result = Classification(
            category=UNCERTAIN, reason=f"It could not be classified: {item['error']}"
        )
        _, root = archive_location(self.hass)
        try:
            relative = await self.hass.async_add_executor_job(
                partial(move_to_category, root, item["relative"], UNCERTAIN, follow=False)
            )
        except OSError:
            return
        data = self.result_data(relative, result, item.get("event"))
        await self.async_publish(data, new_labels=(), live=True, decided=False)
        await self.coordinator.review.async_refresh()

    # ------------------------------------------------------------- one photo

    async def async_classify(
        self,
        relative: str,
        event_data: dict[str, Any] | None = None,
        *,
        sort: bool = True,
        fire_event: bool = True,
        item: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Classify an archived photo, optionally sort it, and announce the result.

        `item` is for a newly arrived one: its entry on the waiting list. Only those
        update sightings and can notify.
        """
        coordinator = self.coordinator
        live = item is not None
        name = relative.rsplit("/", 1)[-1]
        self.busy.add(name)
        try:
            result = await coordinator.classifier.async_classify(relative)
            if live:  # Written down, because a restart can come at any moment.
                item["verdict"] = result.as_dict()
                self._store.async_delay_save(self._data, 1)
            if sort:
                _, root = archive_location(self.hass)
                # Not followed: a person who moved it in the meantime knew better.
                relative = await self.hass.async_add_executor_job(
                    partial(move_to_category, root, relative, result.category, follow=False)
                )
            data = await self._async_announce(
                relative, result, event_data, live=live, fire_event=fire_event
            )
            if live:  # Right now, so that a restart does not announce it again.
                self.waiting.done(item)
                self._store.async_delay_save(self._data, 1)
            if sort and not live:  # What only its clip shows would be lost otherwise.
                data |= await coordinator.videos.async_look_again(relative, fire_event=fire_event)
        finally:
            self.busy.discard(name)
        if sort and not self.batch_running:
            await coordinator.review.async_refresh()
        return data

    async def _async_announce(
        self,
        relative: str,
        result: Classification,
        event_data: dict[str, Any] | None,
        *,
        live: bool,
        fire_event: bool = True,
    ) -> dict[str, Any]:
        data = self.result_data(relative, result, event_data)
        await self.async_publish(
            data,
            new_labels=result.labels,
            live=live,
            decided=result.category != UNCERTAIN,
            fire_event=fire_event,
        )
        if live and is_fresh(taken_at(relative)):
            self.coordinator.videos.async_consider(relative, data)
        return data

    async def async_publish(
        self,
        data: dict[str, Any],
        *,
        new_labels: Iterable[str],
        live: bool,
        decided: bool,
        first: bool = True,
        fire_event: bool = True,
        why_not: str = "not a live photo",
    ) -> None:
        """Count, announce and maybe alert for a classified photo or clip.

        `new_labels` are the animals its photo did not show before. `decided` is
        False when nobody could tell what is in it.
        """
        coordinator = self.coordinator
        relative = data["relative"]
        camera = camera_of(relative)
        taken = taken_at(relative)
        new_labels = list(new_labels)
        if data["category"] == UNCERTAIN:
            coordinator.review.async_record(relative, data)
        coordinator.stats.async_record(
            camera, data, taken, new_labels=new_labels, first=first, live=live, decided=decided
        )
        if not live:
            data["notify"], data["suppressed"] = False, why_not
        elif not is_fresh(taken):
            data["notify"], data["suppressed"] = False, "taken more than a day ago"
        else:
            data["notify"], data["suppressed"] = coordinator.alerts.decide(
                camera, new_labels, data.get("groups")
            )
        if fire_event:
            self.hass.bus.async_fire(EVENT_MEDIA_CLASSIFIED, data)
        if data["notify"]:
            await coordinator.alerts.async_send(data, taken)

    def result_data(
        self, relative: str, result: Classification, event_data: dict[str, Any] | None
    ) -> dict[str, Any]:
        """The content of a classified event."""
        data = {
            "camera_name": self.coordinator.camera_title(camera_of(relative)),
            "taken": with_zone(taken_at(relative)),
            **(event_data or {}),
            **result.as_dict(),
            "relative": relative,
            "media_content_id": media_id_for(self.hass, relative),
            "image_url": self.link(media_url_path(self.hass, relative)),
        }
        data.pop("local_path", None)
        return data

    def link(self, path: str) -> str:
        """A link to one picture that works without signing in, for alerts.

        The iOS app escapes the '?' of a relative link, which breaks the
        signature, so notifications only show the photo with a full URL.
        """
        path = async_sign_path(
            self.hass, path, timedelta(days=NOTIFICATION_LINK_DAYS), use_content_user=True
        )
        try:
            return f"{get_url(self.hass, prefer_external=True, prefer_cloud=True)}{path}"
        except NoURLAvailableError:
            return path

    # --------------------------------------------------------------- archive

    async def async_sort_archive(
        self,
        camera: str | None = None,
        since: str | None = None,
        until: str | None = None,
        include_sorted: bool = False,
        include_by_hand: bool = False,
    ) -> int:
        """Classify and sort archived photos, and clips without one, in the background;
        return how many.

        Without a camera, those with classification turned off are left out.
        """
        clips = self.coordinator.videos.waiting
        if self.batch_running:
            raise RuntimeError("Photos are already being processed")
        self.batch_running = True  # Before the first await: a double tap comes fast.
        self._batch_stop = False
        try:
            cameras = [camera] if camera else self.coordinator.own_folders(classified=True)
            _, root = archive_location(self.hass)
            photos = await self.hass.async_add_executor_job(
                find_photos, root, cameras, since, until
            )
        except BaseException:
            self.batch_running = False
            raise
        if not include_by_hand:
            wanted = self._not_by_hand if include_sorted else self._not_looked_at
            photos = [relative for relative in photos if wanted(relative)]
        # New ones that wait for their next try are tried now, but still as news.
        photos = [r for r in photos if r not in self.waiting and r not in clips]
        self.waiting.all_due()
        clips.all_due()
        self.async_work()
        self.coordinator.videos.async_work()
        if not photos and (self.waiting or clips):  # Nothing else to do, or to report.
            self.batch_running = False
            return 0
        self.batch_total, self.batch_done = len(photos), 0
        self.async_changed()
        self.coordinator.async_background(self._async_batch(photos), "Classify the Reveal archive")
        return len(photos)

    def _not_by_hand(self, relative: str) -> bool:
        return not self.coordinator.review.perhaps_by_hand(relative)

    def _not_looked_at(self, relative: str) -> bool:
        """Whether a photo is unsorted, or in review only because of an outage."""
        folder = folder_of(relative)
        if folder == UNCERTAIN:
            return self.coordinator.review.note(relative).get("source") == "none"
        return folder in (None, *LEGACY_FOLDERS)

    @callback
    def async_cancel_batch(self) -> None:
        """Stop a backlog run after the current photo; what is sorted stays sorted."""
        self._batch_stop = True

    async def _async_patiently(self, relative: str, first: bool) -> dict[str, Any]:
        """Classify an archived photo, even if the model needs a moment for that: one
        photo that took it down must not end the whole run."""
        for _ in range(_WAITS):
            try:
                return await self._async_again(relative)
            except (NotReadyError, RefusedError) as err:
                # Down from the start: better to say so at once.
                if self._batch_stop or (first and isinstance(err, RefusedError)):
                    raise
            await asyncio.sleep(_WAIT_SECONDS)
        return await self._async_again(relative)

    async def _async_again(self, relative: str) -> dict[str, Any]:
        if relative.endswith(VIDEO):
            return await self.coordinator.videos.async_classify_alone(relative)
        return await self.async_classify(relative, fire_event=False)

    async def _async_batch(self, photos: list[str]) -> None:
        categories: dict[str, int] = {}
        sources: dict[str, int] = {}
        failed = in_a_row = 0
        ending = ""
        try:
            for relative in photos:
                if self._batch_stop:
                    ending = "\n\nStopped before the end."
                    break
                try:
                    result = await self._async_patiently(relative, relative == photos[0])
                except FileNotFoundError:
                    pass  # Sorted or deleted meanwhile.
                except NotClassifiedError as err:
                    failed, in_a_row = failed + 1, in_a_row + 1
                    nobody = isinstance(err, (NotReadyError, RefusedError))
                    if in_a_row >= _MAX_FAILURES_IN_A_ROW or nobody:
                        ending = f"\n\nStopped because nothing can be classified now: {err}"
                        break
                except Exception:  # Keep going; the photo stays where it was.
                    _LOGGER.exception("Unable to classify Reveal photo %s", relative)
                    failed += 1
                else:
                    in_a_row = 0
                    for counts, key in ((categories, "category"), (sources, "source")):
                        counts[result[key]] = counts.get(result[key], 0) + 1
                self.batch_done += 1
                self.async_changed()
        except asyncio.CancelledError:
            ending = "\n\nStopped before the end."
            raise
        finally:
            self.batch_running = False
            self.async_changed()
            what = "photos" if all(r.endswith(PHOTO) for r in photos) else "photos and videos"
            self._report_batch(what, categories, sources, failed, ending)
        await self.coordinator.review.async_refresh()

    @callback
    def _report_batch(
        self,
        what: str,
        categories: dict[str, int],
        sources: dict[str, int],
        failed: int,
        ending: str,
    ) -> None:
        names = {"local": "local model", "ai": "AI Task", "none": "nobody"}
        folders = ", ".join(f"{pretty_category(k)} ({v})" for k, v in sorted(categories.items()))
        decided = ", ".join(f"{names.get(k, k)} ({v})" for k, v in sorted(sources.items()))
        persistent_notification.async_create(
            self.hass,
            f"Classified {sum(categories.values())} of {self.batch_total} {what}"
            f"{f', {failed} failed' if failed else ''}.\n\n"
            f"**Decided by:** {decided or 'nothing'}\n\n"
            f"**Sorted into:** {folders or 'nothing'}{ending}",
            title="Trail camera photos sorted",
            notification_id="tactacam_reveal_archive_classified",
        )


def taken_at(relative: str) -> datetime | None:
    """When an archived file was taken."""
    return capture_time(relative.rsplit("/", 1)[-1])
