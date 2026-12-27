"""Photos and clips waiting to be classified.

The list is stored, so a restart, an outage of the AI provider or a model that
is still being downloaded only delays a sighting instead of losing it.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from homeassistant.util import dt as dt_util

from .const import RETRY_MINUTES

# Look again soon when nothing is wrong and it is only too early.
_NOT_READY_MINUTES = 1


class WaitingList:
    """Items by archive-relative path, with a limited number of retries."""

    def __init__(self) -> None:
        self.items: dict[str, dict[str, Any]] = {}

    def load(self, stored: list[dict[str, Any]] | None) -> None:
        """Take over what was waiting before a restart."""
        self.items = {item["relative"]: item for item in stored or [] if item.get("relative")}

    def dump(self) -> list[dict[str, Any]]:
        """What to store."""
        return list(self.items.values())

    def __len__(self) -> int:
        return len(self.items)

    def __contains__(self, relative: str) -> bool:
        return relative in self.items

    def add(self, relative: str, **details: Any) -> None:
        """Put something on the list."""
        self.items.setdefault(relative, {"relative": relative, "tries": 0, **details})

    def due(self) -> list[dict[str, Any]]:
        """What can be tried now, in the order it was added."""
        now = dt_util.utcnow().isoformat()
        return [item for item in self.items.values() if (item.get("after") or "") <= now]

    def all_due(self) -> None:
        """Whatever was in the way is gone: try everything now."""
        for item in self.items.values():
            item.pop("after", None)

    def done(self, item: dict[str, Any]) -> None:
        """Take something off the list."""
        self.items.pop(item["relative"], None)

    def too_early(self, item: dict[str, Any]) -> None:
        """Nothing failed, but it cannot be classified yet."""
        item["after"] = _in(_NOT_READY_MINUTES)

    def failed(self, item: dict[str, Any], error: Exception) -> bool:
        """Plan the next try. Returns True, and drops the item, after the last one."""
        item["error"] = (str(error) or type(error).__name__)[:300]
        if item["tries"] >= len(RETRY_MINUTES):
            self.done(item)
            return True
        item["after"] = _in(RETRY_MINUTES[item["tries"]])
        item["tries"] += 1
        return False


def _in(minutes: float) -> str:
    moment: datetime = dt_util.utcnow() + timedelta(minutes=minutes)
    return moment.isoformat()
