"""Review queue: step through "Needs review" photos and sort them by hand."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from functools import partial
import logging
from typing import TYPE_CHECKING, Any

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.storage import Store

from .archive import (
    ReviewList,
    archive_location,
    camera_names,
    camera_of,
    capture_time,
    folder_of,
    list_review,
    locate_relative,
    move_to_category,
    newest_label,
    photo_of,
)
from .const import DOMAIN
from .labels import (
    COMMON_LABELS,
    FALSE_POSITIVES,
    LEGACY_FOLDERS,
    REFERENCE,
    UNCERTAIN,
    category_folder,
    pretty_category,
)

if TYPE_CHECKING:
    from .coordinator import RevealCoordinator

_LOGGER = logging.getLogger(__name__)

NOTES_LIMIT = 3000
# How many photos sorted by hand are remembered.
BY_HAND_LIMIT = 5000


def _name(relative: str) -> str:
    return relative.rsplit("/", 1)[-1]


class ReviewQueue:
    """The photo being reviewed, with what the classifier thought of it."""

    def __init__(self, hass: HomeAssistant, coordinator: RevealCoordinator) -> None:
        self.hass = hass
        self.coordinator = coordinator
        self._store: Store[dict[str, Any]] = Store(
            hass, 1, f"{DOMAIN}.{coordinator.entry.entry_id}.review"
        )
        self.notes: dict[str, dict[str, Any]] = {}
        self._by_hand: dict[str, None] = {}
        # Nobody kept track of who sorted the photos up to this time.
        self._unknown_until = ""
        self.items: list[str] = []
        self.labels: list[str] = list(COMMON_LABELS)
        self.videos: set[str] = set()
        self.camera_folders: list[str] = []
        self.index = 0
        # The photo the AI is looking at.
        self.asking: str | None = None
        # The last photo that was sorted here: {"file", "from", "to", "by", "note",
        # "by_hand"}, the last one being whether a person had sorted it before.
        self.last: dict[str, Any] | None = None
        self._refresh_lock = asyncio.Lock()
        self._listeners: list[Callable[[], None]] = []

    async def async_load(self) -> None:
        """Read the notes and which photos were sorted by hand."""
        stored = await self._store.async_load() or {}
        self.notes = stored.get("notes", {})
        self._by_hand = dict.fromkeys(stored.get("by_hand", []))
        if "by_hand" in stored:
            self._unknown_until = stored.get("unknown_until", "")
            return
        # Sorted by a release before 1.1, or before the integration was added again.
        _, root = archive_location(self.hass)
        self._unknown_until = await self.hass.async_add_executor_job(newest_label, root)
        await self.async_save()

    async def async_save(self) -> None:
        """Write now."""
        await self._store.async_save(self._data())

    def _data(self) -> dict[str, Any]:
        return {
            "notes": self.notes,
            "by_hand": list(self._by_hand)[-BY_HAND_LIMIT:],
            "unknown_until": self._unknown_until,
        }

    async def async_remove(self) -> None:
        """Delete the stored notes."""
        await self._store.async_remove()

    @callback
    def async_add_listener(self, listener: Callable[[], None]) -> CALLBACK_TYPE:
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    def _changed(self) -> None:
        for listener in list(self._listeners):
            listener()

    # ----------------------------------------------------------------- state

    async def async_refresh(self) -> None:
        """Read again which photos wait, staying at the current one."""
        async with self._refresh_lock:
            _, root = archive_location(self.hass)
            folders = await self.hass.async_add_executor_job(camera_names, root)
            own = {folder for folder in folders if self.coordinator.is_own(folder)}
            found: ReviewList = await self.hass.async_add_executor_job(list_review, root, own)
            current = self.current  # Read now: it may have changed while listing.
            self.items, self.videos = found.photos, found.videos
            self.labels, self.camera_folders = found.labels, found.cameras
            if current in self.items:
                self.index = self.items.index(current)
            self.index = min(self.index, max(len(self.items) - 1, 0))
        self._changed()

    @property
    def current(self) -> str | None:
        """The photo on the review screen."""
        return self.items[self.index] if 0 <= self.index < len(self.items) else None

    @property
    def counts(self) -> dict[str, int]:
        """Photos waiting per camera folder."""
        counts = dict.fromkeys(self.camera_folders, 0)
        for relative in self.items:
            counts[camera_of(relative)] += 1
        return counts

    def note(self, relative: str | None) -> dict[str, Any]:
        """What the classifier thought of a photo."""
        return self.notes.get(_name(relative), {}) if relative else {}

    def sorted_by_hand(self, relative: str) -> bool:
        """Whether a person decided where this photo belongs."""
        return photo_of(_name(relative)) in self._by_hand

    def perhaps_by_hand(self, relative: str) -> bool:
        """Whether that is so or cannot be told. Such labels are not replaced without
        being asked for, but a clip can still add an animal."""
        if self.sorted_by_hand(relative):
            return True
        taken = capture_time(_name(relative))
        return bool(
            taken
            and taken.isoformat() <= self._unknown_until
            and folder_of(relative) not in (None, UNCERTAIN, *LEGACY_FOLDERS)
        )

    @callback
    def async_paired(self, frame: str, photo: str) -> None:
        """A clip got its photo: what a person decided about its frame stays."""
        if self._by_hand.pop(frame, False) is None:
            self._by_hand[photo] = None
        self.notes.pop(frame, None)
        self._store.async_delay_save(self._data, 10)

    @callback
    def async_record(self, relative: str, result: dict[str, Any]) -> None:
        """Remember why a photo went to review, for the review screen."""
        self.notes[_name(relative)] = {
            key: result.get(key) or "" for key in ("subject", "reason", "source", "confidence")
        }
        for name in list(self.notes)[: max(len(self.notes) - NOTES_LIMIT, 0)]:
            del self.notes[name]
        self._store.async_delay_save(self._data, 10)

    # --------------------------------------------------------------- actions

    @callback
    def step(self, delta: int) -> None:
        """Show the next or previous photo."""
        if self.items:
            self.index = (self.index + delta) % len(self.items)
            self._changed()

    async def async_sort(self, label: str, relative: str | None = None) -> str:
        """File a photo and its clip under a label (the current photo by default).

        Raises ValueError when the label has no letters in it, so that a typing
        error does not end up as "empty".
        """
        relative = relative or self._require()
        if not any(c.isalnum() for c in label):
            raise ValueError("Enter the name of an animal")
        folder = label
        if label != REFERENCE:
            folder = category_folder(label, self.coordinator.classifier.aliases)
        if folder in LEGACY_FOLDERS:  # "Unknown" is what the review screen is for.
            folder = UNCERTAIN
        return await self._async_move(relative, folder, by="hand")

    async def _async_move(self, relative: str, folder: str, *, by: str) -> str:
        _, root = archive_location(self.hass)
        try:
            source = await self.hass.async_add_executor_job(locate_relative, root, relative)
            if source is None:
                raise FileNotFoundError(relative)
            moved = await self.hass.async_add_executor_job(move_to_category, root, source, folder)
        except FileNotFoundError:
            await self.async_refresh()  # So that the card does not stay on it.
            raise ValueError("This photo is no longer in the archive") from None
        name = _name(moved)
        by_hand = self._by_hand.pop(photo_of(name), False) is None
        old = source.split("/")[1] if source.count("/") > 1 else None
        self.last = {
            "file": name,
            "from": old,
            "to": folder,
            "by": by,
            "title": pretty_category(folder),
            "note": self.notes.pop(name, None),
            "path": moved,
            "by_hand": by_hand,
        }
        if by == "hand":
            self._by_hand[photo_of(name)] = None
        self._store.async_delay_save(self._data, 10)
        await self.async_refresh()
        return moved

    async def async_undo(self) -> str:
        """Take back the last sorting and show that photo again."""
        if not (last := self.last):
            raise ValueError("There is nothing to undo")
        _, root = archive_location(self.hass)
        try:
            restored = await self.hass.async_add_executor_job(
                partial(
                    move_to_category, root, last["path"], last["from"] or UNCERTAIN, follow=False
                )
            )
        except FileNotFoundError:
            raise ValueError("This photo was moved again in the meantime") from None
        finally:
            self.last = None
        self._by_hand.pop(photo_of(last["file"]), None)
        if last["by_hand"]:  # So was the label that it has again.
            self._by_hand[photo_of(last["file"])] = None
        if last["note"]:
            self.notes[last["file"]] = last["note"]
        self._store.async_delay_save(self._data, 10)
        await self.async_refresh()
        if restored in self.items:
            self.index = self.items.index(restored)
        self._changed()
        return restored

    async def async_ask_ai(self, relative: str | None = None) -> None:
        """Ask the (stronger) AI about a photo; sort it if the AI is sure."""
        if self.asking:
            raise ValueError("The AI is still looking at another photo")
        relative = self.asking = relative or self._require()
        self._changed()
        try:
            result = await self.coordinator.classifier.async_ask_ai(relative)
        finally:
            self.asking = None
            self._changed()
        if relative not in self.items:
            return  # Somebody decided before the AI did.
        half = result.category == FALSE_POSITIVES and relative in self.videos
        if half:  # It only got the photo. The animal can still be in the video.
            result.reason = f"{result.reason} The AI has not seen the video.".strip()
        self.async_record(relative, result.as_dict())
        if half or result.category == UNCERTAIN or result.confidence != "high":
            self._changed()
            return
        await self._async_move(relative, result.category, by="ai")
        _LOGGER.info("AI sorted %s into %s: %s", relative, result.category, result.reason)

    def _require(self) -> str:
        if (relative := self.current) is None:
            raise ValueError("Nothing to review")
        return relative
