"""Repairs notices that offer to solve the problem."""

from __future__ import annotations

from typing import Any

from homeassistant.components.repairs import ConfirmRepairFlow, RepairsFlow
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResult

from .coordinator import coordinators


class RemoveCopiesFlow(ConfirmRepairFlow):
    """Asks before second copies of videos are deleted."""

    async def async_step_confirm(self, user_input: dict[str, str] | None = None) -> FlowResult:
        """Delete them once the user agrees."""
        if user_input is not None:
            for coordinator in coordinators(self.hass):
                await coordinator.videos.async_remove_copies()
        return await super().async_step_confirm(user_input)


async def async_create_fix_flow(
    hass: HomeAssistant, issue_id: str, data: dict[str, Any] | None
) -> RepairsFlow:
    """There is only one such notice."""
    return RemoveCopiesFlow()
