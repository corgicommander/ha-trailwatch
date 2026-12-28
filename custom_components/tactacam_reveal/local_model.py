"""The built-in wildlife model: install it, keep it running, ask it.

SpeciesNet runs in a helper process (speciesnet/worker.py) that exists only
while there is something to classify, so it uses no memory the rest of the
time and cannot disturb Home Assistant. The first use downloads the official
model files (about 500 MB) and converts them; what is kept takes about 400 MB
in Home Assistant's cache folder, which is not part of backups.
"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Callable
from datetime import datetime, timedelta
from enum import StrEnum
import errno
from http import HTTPStatus
import json
import logging
import os
from pathlib import Path
import shutil
import signal
import sys
from typing import Any
from urllib.parse import urlparse
from weakref import WeakSet

from aiohttp import ClientError, ClientTimeout

from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.singleton import singleton
from homeassistant.requirements import (
    RequirementsNotFound,
    async_clear_install_history,
    async_process_requirements,
)

from .const import DOMAIN
from .speciesnet.files import (
    DOWNLOADS,
    KEEP_BYTES,
    WORK_BYTES,
    Download,
    discard_damaged,
    is_ready,
)

_LOGGER = logging.getLogger(__name__)

# Installed when the built-in model is first used, not through the manifest: a
# system it is not available for must still get photos and alerts.
REQUIREMENTS = ["ncnn==1.0.20261020"]
ISSUE_MODEL = "built_in_model_failed"

WORKER = Path(__file__).parent / "speciesnet" / "worker.py"
IDLE = timedelta(minutes=2)
START_TIMEOUT = 120
PREPARE_TIMEOUT = 1800
PHOTO_TIMEOUT = 300
CLIP_TIMEOUT = 1500
CLIP_FRAMES = 6
RETRY_MINUTES = (2, 10, 60, 360)
# A clip's answer holds one JPEG picture on a single line.
_LINE_LIMIT = 32 * 1024 * 1024


class ModelState(StrEnum):
    """What the built-in model is doing."""

    STARTING = "starting"
    DOWNLOADING = "downloading"
    PREPARING = "preparing"
    READY = "ready"
    FAILED = "failed"


class ModelError(HomeAssistantError):
    """The built-in model could not answer."""


class BadFileError(ModelError):
    """The model works, but not with this photo or clip."""


def model_folder(hass: HomeAssistant) -> Path:
    """Where the model files are."""
    return Path(hass.config.cache_path(DOMAIN, "speciesnet"))


def remove_model(hass: HomeAssistant) -> None:
    """Delete the model files. Runs in the executor."""
    _delete(model_folder(hass))


@singleton(f"{DOMAIN}_local_model")
@callback
def async_get_model(hass: HomeAssistant) -> LocalModel:
    """The one built-in model, shared by all accounts."""
    return LocalModel(hass)


class LocalModel:
    """Owns the model files and the helper process."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.folder = model_folder(hass)
        self.state = ModelState.STARTING
        self.progress: int | None = None
        self.error: str | None = None
        self.seconds_per_photo: float | None = None
        self._users: set[str] = set()
        self._listeners: list[Callable[[], None]] = []
        self._setup: asyncio.Task[None] | None = None
        # Failures of the set-up or its test, and files it failed with, since it worked.
        self._failures = 0
        self._crashed_with: set[str] = set()
        self._process: asyncio.subprocess.Process | None = None
        # Those that were ended from here, and not because memory ran out.
        self._ended: WeakSet[asyncio.subprocess.Process] = WeakSet()
        # Set when memory ran out: slower settings need less of it.
        self._save_memory = False
        self._log: deque[str] = deque(maxlen=20)
        self._lock = asyncio.Lock()
        self._request = 0
        self._unsub_idle: CALLBACK_TYPE | None = None
        self._unsub_retry: CALLBACK_TYPE | None = None
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, self._async_shutdown)

    # ------------------------------------------------------------ life cycle

    @callback
    def async_use(self, entry_id: str) -> None:
        """An account wants the model: get it ready in the background."""
        self._users.add(entry_id)
        self._async_begin_setup()

    async def async_release(self, entry_id: str) -> None:
        """An account no longer needs the model."""
        self._users.discard(entry_id)
        if not self._users:
            await self._async_shutdown()
            ir.async_delete_issue(self.hass, DOMAIN, ISSUE_MODEL)

    @callback
    def async_add_listener(self, listener: Callable[[], None]) -> CALLBACK_TYPE:
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    @property
    def ready(self) -> bool:
        """Whether it can be asked."""
        return self.state is ModelState.READY

    @property
    def failed(self) -> bool:
        """Whether it cannot be used for now, so that waiting for it is no use."""
        return self.state is ModelState.FAILED

    @callback
    def _async_begin_setup(self, _now: datetime | None = None) -> None:
        if self._unsub_retry:  # Another account may begin before the time has come.
            self._unsub_retry()
            self._unsub_retry = None
        if self.ready or (self._setup and not self._setup.done()):
            return
        self._setup = self.hass.async_create_background_task(
            self._async_setup(), "Trailwatch wildlife model set-up"
        )

    async def _async_setup(self) -> None:
        """Install, download and prepare whatever is missing."""
        try:
            async_clear_install_history(self.hass)
            await async_process_requirements(self.hass, DOMAIN, REQUIREMENTS, False)
            if not await self.hass.async_add_executor_job(is_ready, self.folder):
                await self._async_download()
                self._async_set(ModelState.PREPARING)
                await self._async_prepare()
            # An empty picture tells whether this computer has what it takes.
            await self._async_exchange({"test": True}, PHOTO_TIMEOUT)
        except (RequirementsNotFound, ModelError, ClientError, TimeoutError, OSError) as err:
            reason = str(err) or type(err).__name__
            if getattr(err, "errno", None) == errno.ENOSPC:
                # Everything else on this disk needs the space more.
                await self.hass.async_add_executor_job(_delete, self.folder)
            elif await self.hass.async_add_executor_job(discard_damaged, self.folder):
                reason = f"a model file was damaged and is downloaded again ({reason})"
            self._async_failed(reason)
            return
        self._failures = 0
        self._async_set(ModelState.READY)
        if not self._crashed_with:  # Else only a real photo can show that it works again.
            ir.async_delete_issue(self.hass, DOMAIN, ISSUE_MODEL)

    @callback
    def _async_failed(self, reason: str, *, file: str | None = None) -> None:
        """Report a problem and try again later: soon when only a file was too much."""
        minutes = RETRY_MINUTES[min(self._failures, len(RETRY_MINUTES) - 1)]
        if file:
            self._crashed_with.add(file)
        else:
            self._failures += 1
        self.error = reason[:300]
        _LOGGER.warning(
            "The built-in wildlife model is not available (%s); trying again in %s minutes",
            self.error,
            minutes,
        )
        self._async_set(ModelState.FAILED, error=self.error)
        # One hiccup is not worth a notice, and neither is one bad photo.
        if self._failures > 1 or len(self._crashed_with) > 1:
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                ISSUE_MODEL,
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key=ISSUE_MODEL,
                translation_placeholders={"error": self.error},
            )
        if self._users:
            self._unsub_retry = async_call_later(
                self.hass, timedelta(minutes=minutes), self._async_begin_setup
            )

    @callback
    def _async_set(
        self, state: ModelState, progress: int | None = None, error: str | None = None
    ) -> None:
        if (state, progress, error) == (self.state, self.progress, self.error):
            return
        self.state, self.progress, self.error = state, progress, error
        self._changed()

    def _changed(self) -> None:
        for listener in list(self._listeners):
            listener()

    async def _async_shutdown(self, _event: Any = None) -> None:
        if self._unsub_retry:
            self._unsub_retry()
            self._unsub_retry = None
        if self._setup and not self._setup.done():
            self._setup.cancel()
            await asyncio.wait({self._setup})  # Else a start right now would find it busy.
        await self._async_stop()
        self.state = ModelState.STARTING

    # ----------------------------------------------------------------- files

    async def _async_download(self) -> None:
        """Fetch the official model files; an interrupted download continues."""
        await self.hass.async_add_executor_job(self._make_room)
        total = sum(download.size for download in DOWNLOADS)
        done = 0
        self._async_set(ModelState.DOWNLOADING, 0)
        for download in DOWNLOADS:
            await self._async_fetch(download, done, total)
            done += download.size

    def _make_room(self) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        have = sum(p.stat().st_size for p in self.folder.iterdir() if p.is_file())
        if shutil.disk_usage(self.folder).free < WORK_BYTES - have:
            # What was downloaded so far would only make it worse.
            _delete(self.folder)
            free = shutil.disk_usage(self.folder.parent).free
            raise ModelError(
                f"setting it up needs {WORK_BYTES / 1e9:.1f} GB of free disk space"
                f" ({KEEP_BYTES / 1e9:.1f} GB afterwards), but only"
                f" {free // 10**8 / 10:.1f} GB is free"
            )

    async def _async_fetch(self, download: Download, done: int, total: int) -> None:
        run = self.hass.async_add_executor_job
        path = self.folder / download.name
        if await run(path.is_file):
            return
        part = path.with_name(f"{path.name}.part")
        have = await run(_size, part)
        async with async_get_clientsession(self.hass).get(
            download.url,
            headers={"Range": f"bytes={have}-"} if have else {},
            timeout=ClientTimeout(total=None, connect=30, sock_read=60),
        ) as response:
            restart = HTTPStatus.OK, HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE
            if have and response.status in restart:
                have = 0  # From the start: this server cannot resume, or not from there.
                await run(part.unlink)
            if response.status >= HTTPStatus.BAD_REQUEST:
                host = urlparse(download.url).hostname
                raise ModelError(f"{host} did not deliver the model (HTTP {response.status})")
            with await run(open, part, "ab") as file:
                async for chunk in response.content.iter_chunked(1024 * 1024):
                    await run(file.write, chunk)
                    have += len(chunk)
                    self._async_set(ModelState.DOWNLOADING, min(99, 100 * (done + have) // total))
        # Whether it is the right file shows when it is converted.
        await run(part.replace, path)

    async def _async_prepare(self) -> None:
        """Check and convert the downloads in a process of its own."""
        process = await self._async_spawn("prepare", str(self.folder))
        try:
            async with asyncio.timeout(PREPARE_TIMEOUT):
                await self._async_read(process)
                await process.wait()
        finally:
            self._kill(process)

    # --------------------------------------------------------------- process

    async def _async_spawn(self, *command: str) -> asyncio.subprocess.Process:
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            str(WORKER),
            *command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=_LINE_LIMIT,
            # Packages may be installed outside Python's default folders.
            env={**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, sys.path))},
        )
        self._log.clear()
        self.hass.async_create_background_task(
            self._async_drain(process), "Trailwatch wildlife model log"
        )
        return process

    async def _async_drain(self, process: asyncio.subprocess.Process) -> None:
        """Keep the helper's messages for error reports."""
        while line := await process.stderr.readline():
            self._log.append(line.decode(errors="replace").rstrip())
            _LOGGER.debug("Helper: %s", self._log[-1])

    async def _async_read(self, process: asyncio.subprocess.Process) -> dict[str, Any]:
        line = await process.stdout.readline()
        if not line:
            code = await process.wait()
            if process in self._ended:
                raise ModelError("it was stopped")
            if code == -signal.SIGKILL:  # Linux does this to win back memory.
                self._save_memory = True
                raise ModelError("the memory of this computer ran out")
            detail = f": {self._log[-1]}" if self._log else ""
            raise ModelError(f"the helper process ended unexpectedly (code {code}){detail}")
        answer = json.loads(line)
        if fatal := answer.get("fatal"):
            self._save_memory = self._save_memory or answer.get("out_of_memory", False)
            raise ModelError(fatal)
        return answer

    async def _async_start(self) -> asyncio.subprocess.Process:
        """The running helper, started if needed. Call with the lock held."""
        if self._process and self._process.returncode is None:
            return self._process
        settings = ["small"] if self._save_memory else []
        process = await self._async_spawn("serve", str(self.folder), *settings)
        try:
            async with asyncio.timeout(START_TIMEOUT):
                await self._async_read(process)
        except BaseException:
            self._kill(process)
            raise
        self._process = process
        self._async_idle_later()
        return process

    @callback
    def _async_idle_later(self) -> None:
        if self._unsub_idle:
            self._unsub_idle()
        self._unsub_idle = async_call_later(self.hass, IDLE, self._async_idle)

    async def _async_idle(self, _now: datetime) -> None:
        self._unsub_idle = None
        if self._lock.locked():
            return  # Busy again; the running request sets a new timer.
        async with self._lock:
            await self._async_stop()

    async def _async_stop(self) -> None:
        if self._unsub_idle:
            self._unsub_idle()
            self._unsub_idle = None
        process, self._process = self._process, None
        if process and process.returncode is None:
            self._ended.add(process)
            process.stdin.close()  # It ends by itself...
            try:
                async with asyncio.timeout(3):
                    await process.wait()
            except TimeoutError:
                self._kill(process)  # ...unless it is in the middle of a photo.

    def _kill(self, process: asyncio.subprocess.Process) -> None:
        if process.returncode is None:
            self._ended.add(process)
            process.kill()

    # -------------------------------------------------------------- requests

    async def async_photo(
        self, path: Path, country: str | None, region: str | None
    ) -> dict[str, Any]:
        """Describe a photo."""
        result = await self._async_ask(
            {"photo": str(path), "country": country, "region": region}, PHOTO_TIMEOUT
        )
        first, self.seconds_per_photo = self.seconds_per_photo is None, result.get("seconds")
        if first:
            self._changed()
        return result

    async def async_clip(
        self, path: Path, ffmpeg: str, country: str | None, region: str | None
    ) -> dict[str, Any]:
        """Describe a clip."""
        request = {"clip": str(path), "ffmpeg": ffmpeg, "frames": CLIP_FRAMES}
        return await self._async_ask(
            {**request, "country": country, "region": region}, CLIP_TIMEOUT
        )

    async def _async_ask(self, request: dict[str, Any], timeout: int) -> dict[str, Any]:
        if not self.ready:
            raise ModelError(f"the built-in wildlife model is not ready ({self.state})")
        try:
            result = await self._async_exchange(request, timeout)
        except BadFileError:
            raise
        except ModelError as err:
            if self.ready:  # Nothing is wrong with the photo: see whether it recovers.
                self._async_failed(str(err), file=request.get("photo") or request.get("clip"))
            raise
        if self._crashed_with:
            self._crashed_with.clear()
            ir.async_delete_issue(self.hass, DOMAIN, ISSUE_MODEL)
        return result

    async def _async_exchange(self, request: dict[str, Any], timeout: int) -> dict[str, Any]:
        """Send one request to the helper and return its answer."""
        async with self._lock:
            saving = self._save_memory
            try:
                answer = await self._async_talk(request, timeout)
            except ModelError:
                if saving or not self._save_memory:
                    raise
                # Memory ran out just now. The slower settings may make do with it.
                answer = await self._async_talk(request, timeout)
            self._async_idle_later()
        if error := answer.get("error"):
            raise BadFileError(error)
        return answer["result"]

    async def _async_talk(self, request: dict[str, Any], timeout: int) -> dict[str, Any]:
        """One line to the helper and one back. Call with the lock held."""
        try:
            process = await self._async_start()
            self._request += 1
            line = json.dumps({"id": self._request, **request}) + "\n"
            process.stdin.write(line.encode())
            async with asyncio.timeout(timeout):
                await process.stdin.drain()
                return await self._async_read(process)
        except (ModelError, OSError, TimeoutError, ValueError) as err:
            await self._async_abandon()
            raise ModelError(
                str(err) or f"the model gave no answer within {timeout} seconds"
            ) from err
        except asyncio.CancelledError:
            # The answer is still to come and would confuse the next request.
            await self._async_abandon()
            raise

    async def _async_abandon(self) -> None:
        if self._process:
            self._kill(self._process)
        await self._async_stop()


def _delete(folder: Path) -> None:
    shutil.rmtree(folder, ignore_errors=True)


def _size(path: Path) -> int:
    return path.stat().st_size if path.is_file() else 0
