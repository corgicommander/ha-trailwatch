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
    camera_of,
    list_review,
    locate_relative,
    move_to_category,
)
from .const import DOMAIN
from .labels import (
    COMMON_LABELS,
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
        self.items: list[str] = []
        self.labels: list[str] = list(COMMON_LABELS)
        self.videos: set[str] = set()
        self.camera_folders: list[str] = []
        self.index = 0
        # The photo the AI is looking at.
        self.asking: str | None = None
        # The last photo that was sorted here: {"file", "from", "to", "by", "note"}.
        self.last: dict[str, Any] | None = None
        self._refresh_lock = asyncio.Lock()
        self._listeners: list[Callable[[], None]] = []

    async def async_load(self) -> None:
        """Read the notes and which photos were sorted by hand."""
        stored = await self._store.async_load() or {}
        self.notes = stored.get("notes", {})
        self._by_hand = dict.fromkeys(stored.get("by_hand", []))

    async def async_save(self) -> None:
        """Write now."""
        await self._store.async_save(self._data())

    def _data(self) -> dict[str, Any]:
        return {"notes": self.notes, "by_hand": list(self._by_hand)[-BY_HAND_LIMIT:]}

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
            found: ReviewList = await self.hass.async_add_executor_job(
                list_review, root, self.coordinator.foreign_folders()
            )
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
        return _name(relative) in self._by_hand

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
        old = source.split("/")[1] if source.count("/") > 1 else None
        self.last = {
            "file": name,
            "from": old,
            "to": folder,
            "by": by,
            "title": pretty_category(folder),
            "note": self.notes.pop(name, None),
            "path": moved,
        }
        if by == "hand":
            self._by_hand.pop(name, None)
            self._by_hand[name] = None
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
        self._by_hand.pop(last["file"], None)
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
        self.async_record(relative, result.as_dict())
        if result.category == UNCERTAIN or result.confidence != "high":
            self._changed()
            return
        await self._async_move(relative, result.category, by="ai")
        _LOGGER.info("AI sorted %s into %s: %s", relative, result.category, result.reason)

    def _require(self) -> str:
        if (relative := self.current) is None:
            raise ValueError("Nothing to review")
        return relative
