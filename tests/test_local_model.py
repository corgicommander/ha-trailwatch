"""Setting up the built-in model, and its helper process."""

from __future__ import annotations

import asyncio
from datetime import timedelta
import os
from pathlib import Path
from unittest.mock import patch

import pytest
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.helpers import issue_registry as ir
from homeassistant.requirements import RequirementsNotFound
from homeassistant.util import dt as dt_util

from custom_components.tactacam_reveal import local_model
from custom_components.tactacam_reveal.local_model import (
    BadFileError,
    LocalModel,
    ModelError,
    ModelState,
)
from custom_components.tactacam_reveal.speciesnet.files import (
    CLASSIFIER_BIN,
    DETECTOR_BIN,
    GEOFENCE,
    LABELS,
    READY,
    TAXONOMY,
    Download,
)

from .conftest import ago
from .fakes import archived, files

MODULE = "custom_components.tactacam_reveal.local_model"
DOWNLOADS = (
    Download("https://files.example/detector", "detector.pt", 5),
    Download("https://files.example/classifier", "classifier.tar.gz", 10),
)


@pytest.fixture(autouse=True)
def fake_worker():
    """The helper process without its models."""
    with (
        patch(f"{MODULE}.WORKER", Path(__file__).parent / "fake_worker.py"),
        patch(f"{MODULE}.DOWNLOADS", DOWNLOADS),
        patch(f"{MODULE}.WORK_BYTES", 1000),
        # Waiting for background tasks includes waiting for the process to end.
        patch(f"{MODULE}.IDLE", timedelta(seconds=0.3)),
        patch(f"{MODULE}.async_process_requirements") as install,
    ):
        yield install


@pytest.fixture
def web(aioclient_mock):
    """Where the model files come from."""
    aioclient_mock.get("https://files.example/detector", content=b"12345")
    aioclient_mock.get("https://files.example/classifier", content=b"1234567890")
    return aioclient_mock


@pytest.fixture
async def model(hass, web):
    """A model that is ready; its process ends with the test."""
    model = LocalModel(hass)
    model.async_use("entry")
    await model._setup
    yield model
    await model.async_release("entry")


def alive(pid: int) -> bool:
    """Whether a process is running."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


async def test_first_use(hass, web, fake_worker) -> None:
    """Install, download, convert, test."""
    model = LocalModel(hass)
    states = []
    model.async_add_listener(lambda: states.append((model.state, model.progress)))
    model.async_use("entry")
    await model._setup
    assert fake_worker.call_args.args[2] == ["ncnn==1.0.20261020"]
    assert [state for state, _ in states] == [
        *[ModelState.DOWNLOADING] * (len(states) - 2),
        ModelState.PREPARING,
        ModelState.READY,
    ]
    assert (model.folder / "prepared").read_text() == "classifier.tar.gz detector.pt"
    await model.async_release("entry")
    # The next start needs no download.
    web.clear_requests()
    model.async_use("entry")
    await model._setup
    assert model.ready
    await model.async_release("entry")


async def test_interrupted_download(hass, aioclient_mock) -> None:
    """It goes on where it stopped."""
    model = LocalModel(hass)
    model.folder.mkdir(parents=True)
    (model.folder / "detector.pt.part").write_bytes(b"123")
    (model.folder / "classifier.tar.gz").write_bytes(b"1234567890")
    aioclient_mock.get("https://files.example/detector", status=206, content=b"45")
    model.async_use("entry")
    await model._setup
    [call] = aioclient_mock.mock_calls
    assert call[3]["Range"] == "bytes=3-"
    assert (model.folder / "detector.pt").read_bytes() == b"12345"
    await model.async_release("entry")


async def test_server_that_cannot_resume(hass, aioclient_mock) -> None:
    """Then it starts again instead of mixing two halves."""
    model = LocalModel(hass)
    model.folder.mkdir(parents=True)
    (model.folder / "detector.pt.part").write_bytes(b"xyz")
    (model.folder / "classifier.tar.gz").write_bytes(b"1234567890")
    aioclient_mock.get("https://files.example/detector", content=b"12345")
    model.async_use("entry")
    await model._setup
    assert (model.folder / "detector.pt").read_bytes() == b"12345"
    await model.async_release("entry")


async def test_requests(hass, model) -> None:
    """Photos and clips go to one process, one after the other."""
    photos = [model.async_photo(Path(f"{n}.jpg"), "USA", "PA") for n in range(3)]
    results = await asyncio.gather(*photos, model.async_clip(Path("a.mp4"), "ffmpeg", "USA", None))
    assert len({result["pid"] for result in results}) == 1
    assert results[0]["request"]["region"] == "PA"
    assert results[3]["request"] | {"id": 0} == {
        "id": 0,
        "clip": "a.mp4",
        "ffmpeg": "ffmpeg",
        "frames": 6,
        "country": "USA",
        "region": None,
    }
    assert model.seconds_per_photo == 1.5


async def test_damaged_photo(hass, model) -> None:
    """Only that photo is a problem."""
    first = await model.async_photo(Path("good.jpg"), None, None)
    with pytest.raises(BadFileError, match="cannot identify"):
        await model.async_photo(Path("damaged.jpg"), None, None)
    assert model.ready
    assert (await model.async_photo(Path("good.jpg"), None, None))["pid"] == first["pid"]


async def test_crash_and_recovery(hass, model) -> None:
    """What the process said last is reported, and it is started again."""
    with pytest.raises(ModelError, match="code 4"):
        await model.async_photo(Path("crash.jpg"), None, None)
    assert model.failed
    with pytest.raises(ModelError, match="not ready"):
        await model.async_photo(Path("good.jpg"), None, None)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=3))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert model.ready
    assert await model.async_photo(Path("good.jpg"), None, None)


async def test_memory_runs_out(hass, model) -> None:
    """The same photo is tried again with slower settings, which need less."""
    first = await model.async_photo(Path("good.jpg"), None, None)
    second = await model.async_photo(Path("large.jpg"), None, None)
    assert model.ready
    assert second["pid"] != first["pid"]
    with pytest.raises(ModelError, match="memory"):
        await model.async_photo(Path("huge.jpg"), None, None)
    assert model.failed


async def test_no_answer(hass, model) -> None:
    """A process that hangs is ended."""
    pid = (await model.async_photo(Path("good.jpg"), None, None))["pid"]
    with patch(f"{MODULE}.PHOTO_TIMEOUT", 0.2), pytest.raises(ModelError, match="no answer"):
        await model.async_photo(Path("hang.jpg"), None, None)
    assert not alive(pid)


async def test_cancelled_request(hass, model) -> None:
    """A late answer must not be taken for that of the next photo."""
    task = hass.async_create_task(model.async_photo(Path("hang.jpg"), None, None))
    await asyncio.sleep(0.3)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert model.ready
    result = await model.async_photo(Path("good.jpg"), None, None)
    assert result["request"]["photo"] == "good.jpg"


async def test_memory_is_given_back(hass, model) -> None:
    """The process ends when there is nothing to do, and with Home Assistant."""
    pid = (await model.async_photo(Path("good.jpg"), None, None))["pid"]
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=3))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert not alive(pid)
    assert model.ready
    second = (await model.async_photo(Path("good.jpg"), None, None))["pid"]
    assert second != pid
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert not alive(second)


async def test_too_little_memory(hass, web) -> None:
    """It says why, reports it when it stays that way, and recovers by itself."""
    model = LocalModel(hass)
    model.folder.mkdir(parents=True)
    for name in (DETECTOR_BIN, CLASSIFIER_BIN, LABELS, TAXONOMY, GEOFENCE, READY, "no_start"):
        (model.folder / name).touch()
    model.async_use("entry")
    await model._setup
    assert model.failed
    assert "300 MB" in model.error
    issues = ir.async_get(hass)
    assert issues.async_get_issue("tactacam_reveal", "built_in_model_failed") is None
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=3))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert issues.async_get_issue("tactacam_reveal", "built_in_model_failed") is not None
    (model.folder / "no_start").unlink()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=30))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert model.ready
    assert issues.async_get_issue("tactacam_reveal", "built_in_model_failed") is None
    await model.async_release("entry")


async def test_notice_when_only_real_photos_fail(hass, model) -> None:
    """Its own test passes every time, so only a real photo can show that it works."""
    issues = ir.async_get(hass)
    for number, name in enumerate(("crash1", "crash1", "crash1", "crash2"), 1):
        assert issues.async_get_issue("tactacam_reveal", "built_in_model_failed") is None
        with pytest.raises(ModelError):
            await model.async_photo(Path(f"{name}.jpg"), None, None)
        # Always soon, because other photos may be waiting.
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=3 * number))
        await hass.async_block_till_done(wait_background_tasks=True)
        assert model.ready
    assert issues.async_get_issue("tactacam_reveal", "built_in_model_failed") is not None
    await model.async_photo(Path("good.jpg"), None, None)
    assert issues.async_get_issue("tactacam_reveal", "built_in_model_failed") is None


async def test_damaged_model_file(hass, model, web) -> None:
    """It is noticed when the model cannot be loaded, and everything is made again."""
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=3))
    await hass.async_block_till_done(wait_background_tasks=True)
    (model.folder / "prepared").unlink()
    (model.folder / DETECTOR_BIN).write_bytes(b"damaged")
    with pytest.raises(ModelError, match="Unable to load"):
        await model.async_photo(Path("good.jpg"), None, None)
    for minutes in (3, 6):
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=minutes))
        await hass.async_block_till_done(wait_background_tasks=True)
    assert model.ready
    assert (model.folder / "prepared").exists()


async def test_no_space_while_downloading(hass, web) -> None:
    """What was downloaded so far must not keep the disk full."""
    model = LocalModel(hass)
    full = OSError(28, "No space left on device")
    with patch.object(LocalModel, "_async_fetch", side_effect=full):
        model.async_use("entry")
        await model._setup
    assert "No space left" in model.error
    assert not model.folder.exists()
    await model.async_release("entry")


async def test_error_while_resuming(hass, aioclient_mock) -> None:
    """A busy server is no reason to throw away what is there."""
    model = LocalModel(hass)
    model.folder.mkdir(parents=True)
    part = model.folder / "detector.pt.part"
    part.write_bytes(b"123")
    aioclient_mock.get("https://files.example/detector", status=503)
    model.async_use("entry")
    await model._setup
    assert model.failed
    assert model.error == "files.example did not deliver the model (HTTP 503)"
    assert part.read_bytes() == b"123"
    await model.async_release("entry")


async def test_reload_during_the_set_up(hass, web) -> None:
    """The next start does not take the cancelled one for its own."""
    model = LocalModel(hass)
    model.async_use("entry")
    await asyncio.sleep(0)
    await model.async_release("entry")
    model.async_use("entry")
    await model._setup
    assert model.ready
    await model.async_release("entry")


async def test_stopped_in_the_middle_of_a_photo(hass, model) -> None:
    """That has nothing to do with memory."""
    task = hass.async_create_task(model.async_photo(Path("slow.jpg"), None, None))
    await asyncio.sleep(0.3)
    with patch(f"{MODULE}.asyncio.timeout", lambda seconds: asyncio.Timeout(0)):
        await model.async_release("entry")
    with pytest.raises(ModelError, match="stopped"):
        await task
    assert not model._save_memory


async def test_disk_is_full(hass, web) -> None:
    """Checked before anything is downloaded."""
    model = LocalModel(hass)
    model.folder.mkdir(parents=True)
    (model.folder / "detector.pt.part").write_bytes(b"123")
    with patch(f"{MODULE}.WORK_BYTES", 10**18):
        model.async_use("entry")
        await model._setup
    assert "disk space" in model.error
    assert web.mock_calls == []
    assert not model.folder.exists()  # What was there would only make it worse.
    await model.async_release("entry")


async def test_planned_retry_that_nobody_needs(hass, web) -> None:
    """Two accounts: one begins again before the time has come, then both stop."""
    model = LocalModel(hass)
    model.folder.mkdir(parents=True)
    (model.folder / "no_start").touch()
    model.async_use("one")
    await model._setup
    model.async_use("two")
    await model._setup
    for name in ("one", "two"):
        await model.async_release(name)
    setup = model._setup
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(hours=7))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert model._setup is setup


async def test_photos_wait_for_the_model(hass, setup, reveal, archive, known, web) -> None:
    """A photo that arrives during the download is sorted right after it."""
    known()
    item = reveal.add("CAM1", ago(minutes=1), 7)
    hold = asyncio.Event()

    async def install(*args):
        await hold.wait()

    with patch(f"{MODULE}.async_process_requirements", install):
        hass.loop.call_later(0.5, hold.set)
        entry = await setup({"classifier": "built_in", "country": "US"}, entry_id="entry")
        await hass.async_block_till_done(wait_background_tasks=True)
    assert files(archive) == [f"Back_Field/deer/{archived(item)}"]
    assert hass.states.get("sensor.tactacam_reveal_built_in_model").state == "ready"
    hass.config_entries.async_update_entry(entry, options={"classifier": "none"})
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("sensor.tactacam_reveal_built_in_model") is None
    # Nobody would find the files of the model, so they go in the next night.
    folder = local_model.model_folder(hass)
    assert folder.is_dir()
    await entry.runtime_data._async_daily_cleanup()
    assert not folder.exists()
    (folder.parent / "thumbnails").mkdir(exist_ok=True)
    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert not folder.parent.exists()


async def test_ai_helps_out(hass, setup, reveal, archive, known, ai, fake_worker) -> None:
    """Where the model cannot be installed, photos still go to the AI."""
    known()
    fake_worker.side_effect = RequirementsNotFound("tactacam_reveal", ["ncnn"])
    entry = await setup(
        {"classifier": "built_in", "ai_task_entity": "ai_task.fast"}, entry_id="entry"
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    item = reveal.add("CAM1", ago(minutes=1), 7)
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert files(archive) == [f"Back_Field/deer/{archived(item)}"]
    assert len(ai.calls) == 1
    assert local_model.async_get_model(hass).failed
    assert await hass.config_entries.async_unload(entry.entry_id)
