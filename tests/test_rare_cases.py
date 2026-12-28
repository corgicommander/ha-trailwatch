"""Interrupted downloads, clips without photos, second looks, several accounts.

Most of these were found by an independent review of version 1.1.
"""

from __future__ import annotations

import asyncio
import base64
from copy import deepcopy
from datetime import timedelta
from threading import Event
from unittest.mock import patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components import persistent_notification
from homeassistant.const import EVENT_HOMEASSISTANT_FINAL_WRITE
from homeassistant.util import dt as dt_util

from custom_components.tactacam_reveal import videos
from custom_components.tactacam_reveal.api import RevealAuthenticationError, RevealError
from custom_components.tactacam_reveal.classifier import Classification
from custom_components.tactacam_reveal.const import DOMAIN
from custom_components.tactacam_reveal.local_model import LocalModel, ModelError
from custom_components.tactacam_reveal.sorting import PhotoSorter

from .conftest import ago
from .fakes import API, CLIP, FRAME, JPEG, archived, files, photo, video
from .test_classifier import HUMAN
from .test_review import ws  # noqa: F401
from .test_videos import SERVER, classified, pass_time, server, subject  # noqa: F401

AI = {"ai_task_entity": "ai_task.fast"}
BLANK = subject("blank", "blank")
COYOTE = subject(name="coyote", genus="canis")


def put(archive, path, content=JPEG):
    """A file from an earlier time."""
    file = archive / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(content)


def place(archive, number, ending=".jpg"):
    """The category folders of the files with a clip number."""
    return [
        path.split("/")[1] if path.count("/") > 1 else "unsorted"
        for path in files(archive)
        if f"SYFW{number:05d}" in path and path.endswith(ending)
    ]


async def night(hass, freezer):
    """Until 3:30, when old empty photos are deleted."""
    now = dt_util.now()
    at = now.replace(hour=3, minute=30, second=0, microsecond=0)
    at += timedelta(days=int(at <= now))
    freezer.move_to(at)
    async_fire_time_changed(hass, at)
    await hass.async_block_till_done(wait_background_tasks=True)


async def press(hass, name):
    """Press a button of the integration."""
    entity = {"entity_id": f"button.tactacam_reveal_{name}"}
    await hass.services.async_call("button", "press", entity, blocking=True)
    await hass.async_block_till_done(wait_background_tasks=True)


async def classify_archive(hass, **data):
    """Run the action and wait for it."""
    result = await hass.services.async_call(
        DOMAIN, "classify_archive", data, blocking=True, return_response=True
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    return result


async def stop_and_start(hass, entry, storage):
    """Home Assistant ends and starts again. Unlike with a reload, the integration is
    not told, and only what is written by then is there afterwards."""
    hass.bus.async_fire(EVENT_HOMEASSISTANT_FINAL_WRITE)
    await hass.async_block_till_done()
    written = deepcopy(storage)
    assert await hass.config_entries.async_unload(entry.entry_id)
    storage.update(written)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)


def slowly(units):
    """Something that takes a while: others get a turn."""

    async def wait():
        for _ in range(60 * units):
            await asyncio.sleep(0)

    return wait()


# -------------------------------------------------------- photos that got lost


async def test_catching_up_is_interrupted(hass, setup, reveal, archive, known, freezer):
    """250 new photos after an outage; the connection breaks after 130 of them."""
    known()
    reveal.add("CAM1", ago(days=30), 1)
    entry = await setup(entry_id="entry")
    for number in range(2, 252):
        reveal.add("CAM1", ago(minutes=1000 - number), number)
    count, broken = 0, True

    async def connection():
        nonlocal count
        count += 1
        if broken and count > 130:
            raise RevealError("download failed: ClientConnectorError")

    reveal.before_download = lambda url: connection()
    await pass_time(hass, freezer, 5)
    assert len(files(archive)) == 131
    assert await hass.config_entries.async_reload(entry.entry_id)  # Not only in memory.
    broken = False
    for _ in range(3):
        await pass_time(hass, freezer, 5)
    assert len(files(archive)) == 251
    assert len(entry.runtime_data._look_back) == 0


async def test_page_that_fails_while_catching_up(hass, setup, reveal, archive, known, freezer):
    """What can be listed is not held up by it, and the rest follows."""
    known()
    reveal.add("CAM1", ago(days=30), 1)
    await setup(entry_id="entry")
    for number in range(2, 352):
        reveal.add("CAM1", ago(minutes=1000 - number), number)
    reveal.fail_page = 2
    await pass_time(hass, freezer, 5)
    assert len(files(archive)) == 201
    reveal.fail_page = None
    for _ in range(2):
        await pass_time(hass, freezer, 5)
    assert len(files(archive)) == 351


async def test_single_failures_in_the_first_sync(hass, setup, reveal, archive, freezer):
    """One older photo and one older clip cannot be downloaded at that moment."""
    items = [reveal.add("CAM1", ago(hours=1000 - n), n) for n in range(300)]
    for number in range(80):
        reveal.videos.insert(0, video("CAM1", ago(hours=999 - number), number))
    reveal.broken = {items[120]["photoId"], reveal.videos[-10]["videoId"]}
    await setup()
    reveal.broken = set()
    for _ in range(3):
        await pass_time(hass, freezer, 6)
    names = files(archive)
    assert sum(name.endswith("_photo.jpg") for name in names) == 300
    assert sum(name.endswith("_video.mp4") for name in names) == 80


async def test_photo_that_leaves_the_list(hass, setup, reveal, archive, known, freezer):
    """It could not be downloaded before a hundred newer ones came."""
    known()
    reveal.add("CAM1", ago(days=2), 1)
    await setup(entry_id="entry")
    lost = reveal.add("CAM1", ago(hours=3), 2)
    reveal.broken = {lost["photoId"]}
    await pass_time(hass, freezer, 5)
    for number in range(3, 103):
        reveal.add("CAM1", ago(minutes=110 - number), number)
    await pass_time(hass, freezer, 5)
    assert len(files(archive)) == 101
    reveal.broken = set()
    for _ in range(3):
        await pass_time(hass, freezer, 6)
    assert archived(lost) in "".join(files(archive))


async def test_looking_back_ends(hass, setup, reveal, archive, freezer):
    """One page of one camera always fails. The other camera does not wait for it."""
    for number in range(700):
        reveal.add("CAM1", ago(hours=1000 - number), number)
    for number in range(150):
        reveal.add("CAM2", ago(hours=1000 - number), number)
    lists = []

    async def recent(api, camera_id, size=100, page=0):
        lists.append((camera_id, page))
        if (camera_id, page) == ("CAM1", 5):
            raise RevealError("photos/v2: HTTP 503")
        return reveal.photos[camera_id][page * size : (page + 1) * size]

    with patch(f"{API}.async_recent_media", recent):
        entry = await setup()
        assert sum(name.startswith("Creek") for name in files(archive)) == 150
        lists.clear()
        for _ in range(48):
            await pass_time(hass, freezer, 30)
    assert lists.count(("CAM1", 5)) == 5  # In a day.
    assert len(entry.runtime_data._look_back) == 0


async def test_photos_that_arrive_late(hass, setup, reveal, archive, ai, known, freezer):
    """A camera had no signal and sends the newest photo first. The others are
    sorted as well, but one from before the camera was known is not news."""
    known()
    first = reveal.add("CAM1", ago(days=10), 1)
    await setup(AI, entry_id="entry")
    newest = photo("CAM1", ago(minutes=1), 4)
    reveal.photos["CAM1"] = [newest, first]
    await pass_time(hass, freezer, 5)
    late = [photo("CAM1", ago(hours=hours), number) for hours, number in ((30, 3), (35, 2))]
    before = photo("CAM1", ago(days=20), 9)
    reveal.photos["CAM1"] = [newest, *late, first, before]
    for _ in range(2):
        await pass_time(hass, freezer, 5)
    assert [place(archive, n) for n in (4, 3, 2, 9)] == [["deer"]] * 3 + [["unsorted"]]


async def test_camera_without_photos(hass, setup, reveal, archive, known, freezer):
    """There is nothing to look for, not with every poll."""
    known()
    entry = await setup(entry_id="entry")
    coordinator = entry.runtime_data
    with (
        patch.object(coordinator, "_async_look_back") as look,
        patch.object(coordinator, "_async_save") as save,
    ):
        for _ in range(3):
            await pass_time(hass, freezer, 5)
        assert not look.called
        assert not save.called
        reveal.add("CAM1", ago(minutes=1), 1)
        await pass_time(hass, freezer, 5)
        assert not look.called
    assert len(files(archive)) == 1


async def test_downloads_turned_off_while_looking_back(hass, setup, reveal, archive, freezer):
    """Then nothing is fetched any more, and nothing waits for it."""
    for number in range(250):
        reveal.add("CAM1", ago(hours=1000 - number), number)
    reveal.videos = [video("CAM1", ago(hours=1), 900)]
    reveal.fail_page = 1
    entry = await setup()
    assert len(files(archive)) == 100  # The clip waits for its photo.
    reveal.fail_page = None
    hass.config_entries.async_update_entry(entry, options={"download_photos": False})
    assert await hass.config_entries.async_reload(entry.entry_id)
    for _ in range(3):
        await pass_time(hass, freezer, 30)
    assert len(files(archive)) == 101
    assert not entry.runtime_data.photos_coming


async def test_everything_known_was_deleted(hass, setup, reveal, archive, ai, known, freezer):
    """In the Reveal app: a hundred older photos move up. They are no news."""
    known()
    reveal.add("CAM1", ago(days=3), 500)
    await setup(AI, entry_id="entry")
    ai.calls.clear()
    reveal.photos["CAM1"] = [photo("CAM1", ago(days=4 + n), 499 - n) for n in range(150)]
    await pass_time(hass, freezer, 5)
    assert len(files(archive)) == 151
    assert ai.calls == []


async def test_added_again_after_a_rename(hass, setup, reveal, archive, freezer, server):  # noqa: F811
    """The camera is known by its id and gets the folder that it had."""
    server.photo(subject())
    server.clip(subject())
    for number in range(20):
        reveal.add("CAM1", ago(hours=60 - number), number)
    reveal.videos = [video("CAM1", ago(hours=1), 7)]
    entry = await setup(SERVER)
    reveal.cameras[0]["name"] = "North Gate"
    await pass_time(hass, freezer, 5)
    before = files(archive)
    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    await setup(SERVER)
    assert files(archive) == before


# ----------------------------------------------------- clips and their photos


async def test_clips_wait_for_their_photos(hass, setup, reveal, archive, freezer, server):  # noqa: F811
    """A new installation: clips of photos that are not on the first page."""
    server.photo(subject())
    server.clip(subject())
    numbers = range(5, 300, 25)
    items = {n: reveal.add("CAM1", ago(hours=6 * (300 - n)), n) for n in range(300)}
    for number in numbers:
        reveal.videos.insert(0, video("CAM1", ago(hours=6 * (300 - number) - 1), number))
        reveal.contents[f"SYFW{number:05d}.mp4"] = f"clip {number}".encode()
    await setup(SERVER)
    await pass_time(hass, freezer, 5)
    names = "\n".join(files(archive))
    assert [n for n in numbers if archived(items[n], "_video.mp4") in names] == list(numbers)


async def test_clip_while_photos_are_downloaded(
    hass, setup, reveal, archive, known, freezer, server  # noqa: F811
):  # fmt: skip
    """30 new photos after a day. The first one sorted asks for its video, which looks
    for clips while the photo of one is still to come."""
    known()
    server.photo(subject())
    server.clip(subject())
    options = {**SERVER, "auto_request_videos": True, "video_request_labels": "deer"}
    entry = await setup(options, entry_id="entry")
    items = [reveal.add("CAM1", ago(hours=20, minutes=-30 * n), 500 + n) for n in range(30)]
    reveal.videos = [video("CAM1", ago(hours=18), 503)]
    reveal.before_download = lambda url: slowly(1)
    real = entry.runtime_data.classifier.async_classify

    async def classify(relative):
        await slowly(4)
        return await real(relative)

    entry.runtime_data.classifier.async_classify = classify
    for _ in range(3):
        await pass_time(hass, freezer, 5)
    assert archived(items[3], "_video.mp4") in "\n".join(files(archive))


async def test_clip_stored_alone_gets_its_photo(
    hass, setup, reveal, archive, known, hass_storage, server  # noqa: F811
):  # fmt: skip
    """'Fetch older photos' brings the photos of clips that 1.0 had to store alone."""
    known()
    server.photo(subject())
    server.clip(subject())
    items = [reveal.add("CAM1", ago(days=60, hours=-n), n) for n in range(130)]
    newest = [f"{item['photoId']}:photo" for item in reveal.photos["CAM1"][:100]]
    hass_storage[f"{DOMAIN}.entry.archive_v3"]["data"]["seen"] = newest[::-1]
    for number, folder in ((5, "coyote"), (6, "falsepositives")):
        clip = video("CAM1", ago(days=59), number)["videoId"]
        name = f"{ago(days=59):%Y-%m-%d_%H-%M-%S}_{clip}"
        put(archive, f"Back_Field/{folder}/{name}_photo.jpg", FRAME)
        put(archive, f"Back_Field/{folder}/{name}_video.mp4", CLIP)
    other = video("CAM1", ago(days=1), 7)["videoId"]  # Much later: from another card.
    put(archive, f"Back_Field/deer/{ago(days=1):%Y-%m-%d_%H-%M-%S}_{other}_video.mp4", CLIP)
    entry = await setup(SERVER, entry_id="entry")
    review = entry.runtime_data.review
    [frame] = [path for path in files(archive) if "/coyote/" in path and path.endswith(".jpg")]
    await review.async_sort("fox", frame)
    await press(hass, "fetch_older_photos")
    names = files(archive)
    for item, folder in ((items[5], "fox/"), (items[6], "")):
        assert f"Back_Field/{folder}{archived(item)}" in names
        assert f"Back_Field/{folder}{archived(item, '_video.mp4')}" in names
    assert len(names) == 30 + 2 + 1  # The frames that stood in for the photos are gone.
    assert review.sorted_by_hand(f"Back_Field/fox/{archived(items[5])}")


async def test_requested_clip_with_a_known_number(
    hass, setup, reveal, archive, known, freezer, server, ws  # noqa: F811
):  # fmt: skip
    """A new card starts at 1 again: two photos have number 7, the newer has its clip."""
    known()
    server.clip(subject())
    old, new = photo("CAM1", ago(days=60), 7), photo("CAM1", ago(days=10), 7)
    put(archive, f"Back_Field/deer/{archived(old)}")
    put(archive, f"Back_Field/deer/{archived(new)}")
    put(archive, f"Back_Field/deer/{archived(new, '_video.mp4')}", b"clip of the newer photo")
    await setup(SERVER, entry_id="entry")
    send = await ws()
    taken = f"{ago(days=60):%Y-%m-%d %H:%M}"
    assert (await send("request_video", archived(old)))["result"]["video"] == "requested"
    freezer.tick(timedelta(seconds=90))
    reveal.contents["SYFW00007.mp4"] = b"clip of the older photo"
    reveal.videos = [video("CAM1", ago(minutes=0), 7)]
    await pass_time(hass, freezer)
    page = (await send("photo", archived(old)))["result"]
    assert page["video"] == "downloaded"
    assert page["video_message"] == f"The video of {taken} has arrived"


async def test_empty_clip_and_the_nightly_cleanup(
    hass, setup, reveal, archive, known, hass_storage, freezer, server, ws  # noqa: F811
):  # fmt: skip
    """An older photo that nobody has looked at. The deer in it has left before the clip
    began. That must not delete both."""
    known()
    server.photo(subject())
    server.clip(BLANK)
    for number in range(100, 220):
        reveal.add("CAM1", ago(days=60, hours=100 - number), number)
    newest = [f"{item['photoId']}:photo" for item in reveal.photos["CAM1"][:100]]
    hass_storage[f"{DOMAIN}.entry.archive_v3"]["data"]["seen"] = newest[::-1]
    await setup({**SERVER, "false_positive_retention_days": 30}, entry_id="entry")
    await press(hass, "fetch_older_photos")
    item = next(p for p in reveal.photos["CAM1"] if "SYFW00105" in p["photoId"])
    send = await ws()
    assert (await send("request_video", archived(item)))["result"]["video"] == "requested"
    freezer.tick(timedelta(minutes=3))
    reveal.videos = [video("CAM1", ago(minutes=0), 105)]
    await pass_time(hass, freezer)
    await night(hass, freezer)
    assert place(archive, 105) + place(archive, 105, ".mp4") == ["unsorted"] * 2


# ---------------------------------------------------------------- second looks


async def test_alert_shows_who_is_new(
    hass, setup, reveal, archive, known, freezer, server, classified, tmp_path  # noqa: F811
):  # fmt: skip
    """The deer of the photo is also the most telling thing in the clip. But the alert
    is about the person who comes later."""
    known()
    server.photo(subject())
    person = {**HUMAN, "time": 7.5}
    server.clip({**subject(), "frames": [{**subject(), "time": 1.0}, person]})
    options = {**SERVER, "quiet_labels": "", "notify_cooldown_minutes": 0}
    await setup(options, entry_id="entry")
    reveal.add("CAM1", ago(minutes=1), 7)
    reveal.videos = [video("CAM1", ago(minutes=0), 7)]
    with patch.object(videos, "async_frame", return_value=JPEG) as frame:
        await pass_time(hass, freezer, 5)
    assert [(e["labels"], e["notify"]) for e in classified] == [
        (["deer"], True),
        (["deer", "human"], True),
    ]
    assert [call.args[2] for call in frame.call_args_list] == [7.5]


async def test_run_with_a_model_that_is_down(hass, setup, archive, known):
    """It says so at once instead of waiting for a quarter of an hour."""
    known()
    for number in range(3):
        put(archive, f"Back_Field/{archived(photo('CAM1', ago(days=number + 1), number))}")
    module = "custom_components.tactacam_reveal"
    no_memory = ModelError("only 300 MB of memory is free")
    with (
        patch.object(LocalModel, "_async_talk", side_effect=no_memory),
        patch(f"{module}.local_model.async_process_requirements"),
        patch(f"{module}.local_model.is_ready", lambda folder: True),
        patch(f"{module}.sorting._WAIT_SECONDS", 3600),
    ):
        entry = await setup({"classifier": "built_in", "country": "US"}, entry_id="entry")
        async with asyncio.timeout(20):
            assert await classify_archive(hass) == {"queued": 3}
        assert not entry.runtime_data.sorter.batch_running
        assert await hass.config_entries.async_unload(entry.entry_id)
    notes = persistent_notification._async_get_or_create_notifications(hass)
    assert "only 300 MB" in str(notes)


async def test_seen_only_in_the_clip(hass, setup, reveal, archive, known, freezer, server):  # noqa: F811
    """Classifying the archive again does not forget what a clip showed."""
    known()
    server.photo(BLANK)
    server.clip(COYOTE)
    await setup({**SERVER, "false_positive_retention_days": 14}, entry_id="entry")
    reveal.add("CAM1", ago(minutes=1), 7)
    reveal.videos = [video("CAM1", ago(minutes=0), 7)]
    await pass_time(hass, freezer, 5)
    assert place(archive, 7) == ["coyote"]
    freezer.tick(timedelta(days=20))
    await classify_archive(hass, include_sorted=True)
    assert place(archive, 7) == ["coyote"]
    await night(hass, freezer)
    assert place(archive, 7) == ["coyote"]


async def test_clip_for_a_photo_from_before_1_1(
    hass, setup, reveal, archive, known, freezer, server, ws  # noqa: F811
):  # fmt: skip
    """Nobody knows who called it empty. The deer in its video counts, or both would be
    deleted in the night."""
    known()
    server.clip(subject())
    item = photo("CAM1", ago(days=40), 7)
    put(archive, f"Back_Field/falsepositives/{archived(item)}")
    await setup({**SERVER, "false_positive_retention_days": 60}, entry_id="entry")
    send = await ws()
    assert (await send("request_video", archived(item)))["result"]["video"] == "requested"
    freezer.tick(timedelta(seconds=90))
    reveal.videos = [video("CAM1", ago(minutes=0), 7)]
    await pass_time(hass, freezer)
    assert place(archive, 7) + place(archive, 7, ".mp4") == ["deer"] * 2


async def test_answer_after_a_second_look(hass, setup, archive, known, server):  # noqa: F811
    """The action's answer says where the photo is in the end."""
    known()
    server.photo(subject())
    server.clip(COYOTE)
    item = photo("CAM1", ago(days=2), 7)
    put(archive, f"Back_Field/{archived(item)}")
    put(archive, f"Back_Field/{archived(item, '_video.mp4')}", CLIP)
    await setup(SERVER, entry_id="entry")
    media = f"media-source://tactacam_reveal/Back_Field/{archived(item)}"
    result = await hass.services.async_call(
        DOMAIN, "classify_media", {"media_content_id": media}, blocking=True, return_response=True
    )
    assert (result["category"], result["labels"]) == ("coyote-deer", ["coyote", "deer"])
    assert f"/coyote-deer/{archived(item)}" in result["media_content_id"]


async def test_clip_that_nobody_could_look_at(
    hass, setup, reveal, archive, freezer, server  # noqa: F811
):  # fmt: skip
    """Archived without a classifier. Then one is chosen, and 'Sort now' pressed."""
    server.photo(BLANK)
    server.clip(COYOTE)
    reveal.add("CAM1", ago(days=2), 7)
    reveal.videos = [video("CAM1", ago(days=1), 7)]
    entry = await setup({"classifier": "none"})
    hass.config_entries.async_update_entry(entry, options=SERVER)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    await press(hass, "process_whole_backlog")
    assert place(archive, 7) == ["coyote"]


async def test_clip_without_a_photo_in_a_run(
    hass, setup, reveal, archive, freezer, server, classified, aioclient_mock  # noqa: F811
):  # fmt: skip
    """Stored without a classifier, which is chosen later. There is no photo to find it
    by. The first run fails, and the next one does not."""
    reveal.videos = [video("CAM1", ago(days=1), 7)]
    # The photo of this one is sorted, and the clip belongs to it.
    pair = archived(photo("CAM1", ago(days=2), 8))
    put(archive, f"Back_Field/deer/{pair}")
    put(archive, f"Back_Field/{pair.replace('_photo.jpg', '_video.mp4')}", CLIP)
    entry = await setup({"classifier": "none"}, entry_id="entry")
    await pass_time(hass, freezer, 5)
    hass.config_entries.async_update_entry(entry, options=SERVER)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    aioclient_mock.post("http://server:8765/v1/classify_video", exc=TimeoutError())
    assert await classify_archive(hass) == {"queued": 1}
    assert place(archive, 7, ".mp4") == ["unsorted"]
    aioclient_mock.clear_requests()
    server.health(json={"status": "ok", "version": "0.2.1"})
    server.clip(COYOTE)
    assert await classify_archive(hass) == {"queued": 1}
    assert place(archive, 7) + place(archive, 7, ".mp4") == ["coyote"] * 2
    assert place(archive, 8) == ["deer"]
    assert classified == []  # Old, so no news.
    notes = persistent_notification._async_get_or_create_notifications(hass)
    assert "Classified 1 of 1 photos and videos" in str(notes)


async def test_waiting_clip_in_a_run(
    hass, setup, reveal, archive, known, freezer, server, classified, aioclient_mock  # noqa: F811
):  # fmt: skip
    """It is tried at once, but as news: it can still cause an alert."""
    known()
    url = "http://server:8765/v1/classify_video"
    aioclient_mock.post(url, status=500, json={"detail": "ffmpeg failed"})
    await setup({**SERVER, "quiet_labels": ""}, entry_id="entry")
    reveal.videos = [video("CAM1", ago(minutes=0), 7)]
    for _ in range(3):
        await pass_time(hass, freezer, 5)
    assert place(archive, 7, ".mp4") == ["unsorted"]
    aioclient_mock.clear_requests()
    server.health(json={"status": "ok", "version": "0.2.1"})
    server.clip(COYOTE)
    assert await classify_archive(hass) == {"queued": 0}
    assert place(archive, 7) + place(archive, 7, ".mp4") == ["coyote"] * 2
    assert [(event["labels"], event["notify"]) for event in classified] == [(["coyote"], True)]


async def test_unsure_clip_of_an_empty_photo(
    hass, setup, reveal, archive, known, freezer, server  # noqa: F811
):  # fmt: skip
    """The clip surely shows an animal; only the species is not clear."""
    known()
    server.photo(BLANK)
    server.clip({**subject(score=0.6), "detections": [{"label": "animal", "confidence": 0.95}]})
    entry = await setup(SERVER, entry_id="entry")
    reveal.add("CAM1", ago(minutes=1), 7)
    reveal.videos = [video("CAM1", ago(minutes=0), 7)]
    await pass_time(hass, freezer, 5)
    assert place(archive, 7) == ["uncertain"]
    assert len(entry.runtime_data.review.items) == 1


async def test_person_in_the_photo_of_a_clip(
    hass, setup, reveal, archive, known, freezer, server, classified  # noqa: F811
):  # fmt: skip
    """The clip shows the deer that came later and is there before anybody has looked at
    the photo. Both count."""
    known()
    server.clip(subject())
    options = {**SERVER, "quiet_labels": "", "notify_cooldown_minutes": 0}
    entry = await setup(options, entry_id="entry")
    for number in range(20):
        reveal.add("CAM1", ago(minutes=60 - 2 * number), 500 + number)
    reveal.videos = [video("CAM1", ago(minutes=50), 503)]

    async def classify(relative):
        if not (archive / relative).is_file():
            raise FileNotFoundError(relative)
        await slowly(4)
        labels = ["human"] if "SYFW00503" in relative else []
        category = labels[0] if labels else "falsepositives"
        return Classification(category=category, labels=labels, source="local")

    entry.runtime_data.classifier.async_classify = classify
    reveal.before_download = lambda url: slowly(1)
    for _ in range(3):
        await pass_time(hass, freezer, 5)
    assert [e["labels"] for e in classified if e["notify"]] == [["human"], ["deer", "human"]]
    assert place(archive, 503) == ["deer-human"]


async def test_photo_that_arrives_while_its_clip_is_judged(
    hass, setup, reveal, archive, known, freezer, server, classified  # noqa: F811
):  # fmt: skip
    """In the same moment. It is judged first nevertheless."""
    known()
    server.photo({**HUMAN})
    server.clip(subject())
    entry = await setup(SERVER, entry_id="entry")
    item = photo("CAM1", ago(minutes=2), 7)
    relative = f"Back_Field/{archived(item)}"
    put(archive, relative)
    put(archive, f"Back_Field/{archived(item, '_video.mp4')}", CLIP)
    manager, real = entry.runtime_data.videos, entry.runtime_data.classifier.async_local_clip

    async def look(clip):
        answer = await real(clip)
        entry.runtime_data.sorter.async_add(relative, {"photo_id": item["photoId"]})
        return answer

    entry.runtime_data.classifier.async_local_clip = look
    manager.waiting.add(relative.replace("_photo.jpg", "_video.mp4"), live=True)
    manager.async_work()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert classified == []
    entry.runtime_data.classifier.async_local_clip = real
    for _ in range(2):
        await pass_time(hass, freezer, 5)
    assert [event["labels"] for event in classified] == [["human"], ["deer", "human"]]


async def test_next_try_without_reveal(
    hass, setup, reveal, archive, known, freezer, ai, classified  # noqa: F811
):  # fmt: skip
    """The AI is back after five minutes. Reveal is not, and is not needed for that."""
    known()
    await setup(AI, entry_id="entry")
    ai.answer = RuntimeError("overloaded")
    reveal.add("CAM1", ago(minutes=1), 7)
    await pass_time(hass, freezer, 5)
    ai.says("deer")
    reveal.error = RevealError("HTTP 503")
    for _ in range(6):
        await pass_time(hass, freezer, 1)
    assert [event["labels"] for event in classified] == [["deer"]]


async def test_clip_that_is_given_up(hass, setup, reveal, archive, known, freezer, aioclient_mock):
    """It has no photo, but has to show up on the review screen."""
    known()
    aioclient_mock.get("http://server:8765/health", exc=TimeoutError())
    entry = await setup(SERVER, entry_id="entry")
    reveal.videos = [video("CAM1", ago(minutes=0), 7)]
    with patch.object(videos, "async_frame", return_value=FRAME):
        for _ in range(30):
            await pass_time(hass, freezer, 60)
    assert place(archive, 7) + place(archive, 7, ".mp4") == ["uncertain"] * 2
    assert len(entry.runtime_data.review.items) == 1


async def test_backlog_run_leaves_news_alone(
    hass, setup, reveal, archive, known, freezer, ai, classified  # noqa: F811
):  # fmt: skip
    """A new photo waits for its next try when 'Process recent photos' is pressed. It
    is tried at once, but still causes its alert."""
    known()
    await setup({**AI, "auto_request_videos": True}, entry_id="entry")
    ai.answer = RuntimeError("overloaded")
    item = reveal.add("CAM1", ago(minutes=1), 7)
    await pass_time(hass, freezer, 5)
    ai.says("human")
    await press(hass, "process_recent_photos")
    assert [event["notify"] for event in classified] == [True]
    assert reveal.requests == [item["photoId"]]
    assert hass.states.get("sensor.back_field_sightings_today").state == "1"


async def test_restart_between_sorting_and_telling(
    hass, setup, reveal, archive, known, freezer, server, classified  # noqa: F811
):  # fmt: skip
    """The photo is in its folder already, but nobody was told about it."""
    known()
    server.photo(subject())
    server.clip({**COYOTE})
    options = {**SERVER, "quiet_labels": "", "notify_cooldown_minutes": 0}
    entry = await setup(options, entry_id="entry")
    reveal.add("CAM1", ago(minutes=1), 7)
    with patch.object(PhotoSorter, "async_publish", side_effect=asyncio.CancelledError):
        await pass_time(hass, freezer, 5)
    assert place(archive, 7) == ["deer"]
    assert classified == []
    assert await hass.config_entries.async_reload(entry.entry_id)
    await pass_time(hass, freezer, 1)
    assert [(e["media_type"], e["labels"], e["notify"]) for e in classified] == [
        ("photo", ["deer"], True)
    ]
    # The same with a clip that shows something new.
    reveal.videos = [video("CAM1", ago(minutes=0), 7)]
    with patch.object(PhotoSorter, "async_publish", side_effect=asyncio.CancelledError):
        await pass_time(hass, freezer, 5)
    assert place(archive, 7) == ["coyote-deer"]
    assert len(classified) == 1
    assert await hass.config_entries.async_reload(entry.entry_id)
    await pass_time(hass, freezer, 1)
    assert [(e["media_type"], e["labels"], e["notify"]) for e in classified[1:]] == [
        ("video", ["coyote", "deer"], True)
    ]


async def test_stop_right_after_a_clip_was_stored(
    hass, setup, reveal, archive, known, freezer, server, classified, hass_storage  # noqa: F811
):  # fmt: skip
    """The next start finds the file, and must not take it for one that was dealt with."""
    known()
    server.photo(subject())
    server.clip(COYOTE)
    options = {**SERVER, "quiet_labels": "", "notify_cooldown_minutes": 0}
    entry = await setup(options, entry_id="entry")
    reveal.add("CAM1", ago(minutes=1), 7)
    for _ in range(2):
        await pass_time(hass, freezer, 5)
    store_clip = videos._store_clip

    def store(*args):
        store_clip(*args)
        raise asyncio.CancelledError

    reveal.videos = [video("CAM1", ago(minutes=0), 7)]
    with patch.object(videos, "_store_clip", store):
        entry.runtime_data.videos.async_sync()
        await hass.async_block_till_done(wait_background_tasks=True)
    assert place(archive, 7, ".mp4") == ["deer"]
    await stop_and_start(hass, entry, hass_storage)
    await pass_time(hass, freezer, 5)
    assert place(archive, 7) + place(archive, 7, ".mp4") == ["coyote-deer"] * 2
    assert [(event["media_type"], event["notify"]) for event in classified] == [
        ("photo", True),
        ("video", True),
    ]


async def test_stop_right_after_a_button(hass, setup, reveal, archive, known, hass_storage):
    """The older photos that somebody asked for are fetched after the start."""
    known()
    for number in range(130):
        reveal.add("CAM1", ago(hours=900 - number), number)
    newest = [f"{item['photoId']}:photo" for item in reveal.photos["CAM1"][:100]]
    hass_storage["tactacam_reveal.entry.archive_v3"]["data"]["seen"] = newest
    entry = await setup(entry_id="entry")
    with patch.object(entry.runtime_data, "_async_archive_soon"):
        entry.runtime_data.async_fetch_older()
    assert files(archive) == []
    await stop_and_start(hass, entry, hass_storage)
    assert len(files(archive)) == 30


async def test_stop_while_the_next_photo_is_looked_at(
    hass, setup, reveal, archive, known, freezer, server, classified, hass_storage  # noqa: F811
):  # fmt: skip
    """Others were announced already, and must not be announced again."""
    known()
    server.photo(subject())
    options = {**SERVER, "quiet_labels": "", "notify_cooldown_minutes": 0}
    entry = await setup(options, entry_id="entry")
    coordinator = entry.runtime_data
    classify, sent = coordinator.classifier.async_classify, []

    async def one_takes_long(relative):
        if "SYFW00007" in relative:
            await asyncio.Event().wait()
        return await classify(relative)

    async def send(data, taken):
        """It takes seconds, in which what is known by now is saved."""
        freezer.tick(timedelta(seconds=3))
        async_fire_time_changed(hass)
        await slowly(1)
        sent.append(data["relative"])

    for number in (7, 8, 9):
        reveal.add("CAM1", ago(minutes=10 - number), number)
    with (
        patch.object(coordinator.classifier, "async_classify", one_takes_long),
        patch.object(coordinator.alerts, "async_send", send),
    ):
        freezer.tick(timedelta(minutes=5, seconds=1))
        async_fire_time_changed(hass)
        for _ in range(500):
            await hass.async_add_executor_job(Event().wait, 0.01)
            if len(sent) == 2:
                break
        await stop_and_start(hass, entry, hass_storage)
    assert sorted(event["photo_id"][-6:] for event in classified) == ["07.jpg", "08.jpg", "09.jpg"]


async def test_tried_for_most_of_a_day(hass, setup, reveal, archive, known, freezer):
    """Memory is short for a while: the helper is killed whenever it gets a photo, but
    its own test works. The tries are used up long before the time is."""
    known()
    start, tried = dt_util.utcnow(), []

    async def talk(self, request, timeout):
        if request.get("test"):
            return {"result": {}}
        tried.append(dt_util.utcnow())
        if dt_util.utcnow() - start < timedelta(minutes=20):
            raise ModelError("the memory of this computer ran out")
        return {"result": {**subject(), "seconds": 3}}

    module = "custom_components.tactacam_reveal.local_model"
    with (
        patch.object(LocalModel, "_async_talk", talk),
        patch(f"{module}.async_process_requirements"),
        patch(f"{module}.is_ready", lambda folder: True),
    ):
        entry = await setup({"classifier": "built_in", "country": "US"}, entry_id="entry")
        reveal.add("CAM1", ago(minutes=1), 7)
        for _ in range(40):
            await pass_time(hass, freezer, 1)
        assert await hass.config_entries.async_unload(entry.entry_id)
    assert len(tried) > 2
    assert place(archive, 7) == ["deer"]


async def test_one_bad_photo_holds_nobody_up(hass, setup, reveal, archive, known, freezer):
    """It takes the helper process down, and passes for a problem of the model."""
    known()
    tried = []

    async def talk(self, request, timeout):
        name = request.get("photo", "")
        tried.append(name)
        if "SYFW00009" in name:
            raise ModelError("the helper process ended unexpectedly (code 4)")
        return {"result": {**subject(), "seconds": 3}}

    module = "custom_components.tactacam_reveal.local_model"
    with (
        patch.object(LocalModel, "_async_talk", talk),
        patch(f"{module}.async_process_requirements"),
        patch(f"{module}.is_ready", lambda folder: True),
    ):
        entry = await setup({"classifier": "built_in", "country": "US"}, entry_id="entry")
        for number in range(10):  # The bad one is the newest.
            reveal.add("CAM1", ago(minutes=20 - number), number)
        for _ in range(8):
            await pass_time(hass, freezer, 1)
        assert [place(archive, n) for n in range(10)] == [["deer"]] * 9 + [["unsorted"]]
        reveal.add("CAM1", ago(minutes=0), 10)
        for _ in range(60 * 20):
            await pass_time(hass, freezer, 1)
        assert await hass.config_entries.async_unload(entry.entry_id)
    assert place(archive, 10) == ["deer"]
    assert place(archive, 9) == ["uncertain"]
    assert sum("SYFW00009" in name for name in tried) == 6


async def test_run_goes_on_after_a_crash(hass, setup, archive, known):
    """One photo takes the helper process down. All others are sorted nevertheless."""
    known()
    items = [photo("CAM1", ago(days=20 - n), n) for n in range(12)]
    for item in items:
        put(archive, f"Back_Field/{archived(item)}")

    async def talk(self, request, timeout):
        if "SYFW00003" in request.get("photo", ""):
            raise ModelError("the helper process ended unexpectedly (code 4)")
        return {"result": {**subject(), "seconds": 3}}

    module = "custom_components.tactacam_reveal"
    with (
        patch.object(LocalModel, "_async_talk", talk),
        patch(f"{module}.local_model.async_process_requirements"),
        patch(f"{module}.local_model.is_ready", lambda folder: True),
        patch(f"{module}.local_model.RETRY_MINUTES", (0.001,)),
        patch(f"{module}.sorting._WAIT_SECONDS", 0.02),
    ):
        entry = await setup({"classifier": "built_in", "country": "US"}, entry_id="entry")
        assert await classify_archive(hass) == {"queued": 12}
        assert await hass.config_entries.async_unload(entry.entry_id)
    assert [place(archive, n) for n in range(12)] == [
        ["unsorted"] if n == 3 else ["deer"] for n in range(12)
    ]


# ------------------------------------------------------------- people, accounts


async def test_clip_labelled_by_hand(
    hass, setup, reveal, archive, known, freezer, aioclient_mock, classified  # noqa: F811
):  # fmt: skip
    """A clip without a photo waits for the sleeping server; a person labels it."""
    known()
    aioclient_mock.get("http://server:8765/health", exc=TimeoutError())
    entry = await setup(SERVER, entry_id="entry")
    reveal.videos = [video("CAM1", ago(minutes=0), 7)]
    for _ in range(2):  # Its photo could be on the way.
        await pass_time(hass, freezer, 5)
    [clip] = files(archive)
    await entry.runtime_data.review.async_sort("fox", clip)
    aioclient_mock.clear_requests()
    aioclient_mock.get("http://server:8765/health", json={"status": "ok"})
    answer = {**subject(), "frame_jpeg": base64.b64encode(FRAME).decode()}
    aioclient_mock.post("http://server:8765/v1/classify_video", json=answer)
    for _ in range(3):
        await pass_time(hass, freezer, 6)
    assert place(archive, 7, ".mp4") == ["fox"]
    assert not any(event["notify"] for event in classified)


async def test_labelled_while_its_clip_is_judged(
    hass, setup, reveal, archive, known, freezer, server  # noqa: F811
):  # fmt: skip
    """The person is faster by a moment. The label stays as it was said."""
    known()
    server.photo(BLANK)
    server.clip(COYOTE)
    entry = await setup(SERVER, entry_id="entry")
    item = reveal.add("CAM1", ago(minutes=1), 7)
    await pass_time(hass, freezer, 5)
    review, real, tried = entry.runtime_data.review, videos.move_to_category, []

    def move(root, relative, folder, **kwargs):
        tried.append(folder)
        if len(tried) == 1:
            sort = review.async_sort("fox", f"Back_Field/{archived(item)}")
            asyncio.run_coroutine_threadsafe(sort, hass.loop).result()
        return real(root, relative, folder, **kwargs)

    reveal.videos = [video("CAM1", ago(minutes=0), 7)]
    with patch.object(videos, "move_to_category", move):
        await pass_time(hass, freezer, 5)
    assert tried == ["coyote"]
    assert place(archive, 7) + place(archive, 7, ".mp4") == ["fox"] * 2


async def test_undo_back_to_a_persons_label(hass, setup, archive, known, server):  # noqa: F811
    """Fox, then dog by mistake, then Undo: fox is still what a person said."""
    known()
    server.photo(subject())
    entry = await setup(SERVER, entry_id="entry")
    name = archived(photo("CAM1", ago(days=2), 7))
    put(archive, f"Back_Field/uncertain/{name}")
    review = entry.runtime_data.review
    for label in ("fox", "dog"):
        await review.async_sort(label, f"Back_Field/{name}")
    await review.async_undo()
    await classify_archive(hass, include_sorted=True)
    assert place(archive, 7) == ["fox"]


async def test_other_account_that_is_not_running(hass, setup, reveal, archive, freezer):
    """It keeps its empty photos for ever. The one with a time limit leaves them alone,
    and its photos to review as well."""
    camera = {c["cameraId"]: c for c in reveal.cameras}
    rejected = False

    async def cameras(api):
        if api._username == "b" and rejected:
            raise RevealAuthenticationError("Incorrect username or password")
        return [dict(camera["CAM2" if api._username == "b" else "CAM1"])]

    old = photo("CAM2", ago(days=20), 3)
    put(archive, f"Creek/falsepositives/{archived(old)}")
    put(archive, f"Creek/uncertain/{archived(photo('CAM2', ago(days=20), 4))}")
    put(archive, f"Former/falsepositives/{archived(photo('CAM3', ago(days=20), 5))}")
    with patch(f"{API}.async_cameras", cameras):
        for name, days in (("a", 7), ("b", 0)):
            entry = MockConfigEntry(
                domain=DOMAIN,
                entry_id=name,
                data={"username": name, "password": "x"},
                options={"false_positive_retention_days": days},
            )
            await setup(entry=entry)
        rejected = True
        await hass.config_entries.async_reload("b")
        await hass.async_block_till_done(wait_background_tasks=True)
        await night(hass, freezer)
        assert len(files(archive)) == 3
        review = hass.config_entries.async_get_entry("a").runtime_data.review
        await review.async_refresh()
        assert review.items == []
        # Once it is known whose cameras are whose, a former one is cleaned up again.
        rejected = False
        await hass.config_entries.async_reload("b")
        await hass.async_block_till_done(wait_background_tasks=True)
        await hass.config_entries.async_get_entry("a").runtime_data.review.async_refresh()
        await night(hass, freezer)
    assert {path.split("/")[0] for path in files(archive)} == {"Creek"}


async def test_camera_that_is_replaced(hass, setup, reveal, archive, known, freezer):
    """The new one has the same name, and gets the settings of the old one."""
    known()
    options = {"cameras": {"Back_Field": {"notify": False}}}
    entry = await setup(options, entry_id="entry")
    reveal.cameras[0]["cameraId"] = "CAM9"
    await pass_time(hass, freezer, 5)
    assert entry.runtime_data.folders == {"CAM2": "Creek", "CAM9": "Back_Field"}


async def test_two_folders_of_one_camera(hass, setup, reveal, archive):
    """Version 1.0 made a new one with every new name. The present name counts."""
    for number, folder in enumerate(("Aspen", "Back_Field", "Zoo")):
        put(archive, f"{folder}/deer/{archived(photo('CAM1', ago(days=30 - number), number))}")
    entry = await setup()
    assert entry.runtime_data.folders["CAM1"] == "Back_Field"


async def test_reference_photo_survives_the_clean_up(hass, setup, archive, known):
    """The still of a second copy is the reference photo that a person chose."""
    known()
    item = photo("CAM1", ago(days=3), 7)
    copy = f"2026-12-20_10-00-00_CAM1-{ago(days=2):%m%d%Y%H%M%S}-SYFW00007"
    put(archive, f"Back_Field/falsepositives/{archived(item)}")
    put(archive, f"Back_Field/falsepositives/{archived(item, '_video.mp4')}", CLIP)
    put(archive, f"Back_Field/reference/{copy}_photo.jpg", FRAME)
    put(archive, f"Back_Field/reference/{copy}_video.mp4", CLIP)
    entry = await setup(entry_id="entry")
    await entry.runtime_data.videos.async_remove_copies()
    assert f"Back_Field/reference/{copy}_photo.jpg" in files(archive)


@pytest.mark.parametrize(
    ("folder", "labels"),
    [
        ("lion-mountain", ["mountain_lion"]),
        ("fox-red", ["fox"]),
        ("turkey-wild", ["turkey"]),
    ],
)
async def test_names_that_were_split(hass, setup, archive, folder, labels):
    """Version 1.0 made two animals of them. The folders stay; the filter knows better."""
    put(archive, f"Back_Field/{folder}/{archived(photo('CAM1', ago(days=3), 7))}")
    entry = await setup()
    offered = entry.runtime_data.review.labels
    assert set(labels) <= set(offered)
    assert set(folder.split("-")) & set(offered) <= {*labels, "fox"}
