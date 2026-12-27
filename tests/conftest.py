"""Fixtures: Home Assistant with the integration and a fake Reveal account."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Callable, Generator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from custom_components.tactacam_reveal.const import DOMAIN

from .fakes import FakeAI, FakeReveal


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Let Home Assistant load the integration."""


@pytest.fixture
def hass_config_dir(tmp_path: Path) -> str:
    """A configuration folder of its own for every test."""
    folder = tmp_path / "config"
    folder.mkdir()
    return str(folder)


@pytest.fixture
def reveal() -> Generator[FakeReveal]:
    """A Reveal account with two cameras."""
    fake = FakeReveal()
    with fake.patched():
        yield fake


@pytest.fixture
def ai(hass: HomeAssistant) -> FakeAI:
    """AI Task entities that answer what a test tells them to."""
    return FakeAI(hass)


@pytest.fixture
def archive(hass: HomeAssistant) -> Path:
    """The archive folder."""
    media = Path(hass.config.config_dir) / "media"
    media.mkdir()
    hass.config.media_dirs = {"local": str(media)}
    return media / DOMAIN


@pytest.fixture
async def setup(
    hass: HomeAssistant, reveal: FakeReveal, archive: Path
) -> AsyncGenerator[Callable[..., Any]]:
    """Set up an account; call it with options."""

    async def run(options: dict[str, Any] | None = None, **kwargs: Any) -> MockConfigEntry:
        entry = kwargs.pop("entry", None) or MockConfigEntry(
            domain=DOMAIN,
            title="Tactacam Reveal",
            data={"username": "me@example.com", "password": "secret"},
            options=options or {},
            **kwargs,
        )
        if entry.entry_id not in {e.entry_id for e in hass.config_entries.async_entries(DOMAIN)}:
            entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        return entry

    # The web page and card need the real frontend, which is not under test.
    with patch("custom_components.tactacam_reveal._async_register_frontend", autospec=True):
        yield run


@pytest.fixture
def known(hass_storage: dict[str, Any]) -> Callable[..., None]:
    """Pretend that the cameras' history was archived in an earlier run."""

    def run(entry_id: str = "entry") -> None:
        hass_storage[f"{DOMAIN}.{entry_id}.archive_v3"] = {
            "version": 1,
            "minor_version": 1,
            "key": f"{DOMAIN}.{entry_id}.archive_v3",
            "data": {"seen": ["old:photo"], "cameras": ["CAM1", "CAM2"]},
        }
        hass_storage[f"{DOMAIN}.{entry_id}.videos"] = {
            "version": 1,
            "minor_version": 1,
            "key": f"{DOMAIN}.{entry_id}.videos",
            "data": {"synced": True},
        }

    return run


def ago(**kwargs: float) -> datetime:
    """A camera's local time some time ago."""
    return dt_util.now().replace(tzinfo=None, microsecond=0) - timedelta(**kwargs)
