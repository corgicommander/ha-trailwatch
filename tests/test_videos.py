"""Clips: requests, pairing, classification."""

from __future__ import annotations

import base64
from datetime import datetime, timedelta
import io

from PIL import Image
import pytest
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from homeassistant.helpers import issue_registry as ir

from custom_components.tactacam_reveal import gallery, repairs, videos
from custom_components.tactacam_reveal.api import RevealError, RevealRefusedError

from .conftest import ago
from .fakes import CLIP, FRAME, JPEG, archived, files, photo, video

SERVER = {"classifier": "server", "classifier_url": "http://server:8765"}
AI = {"ai_task_entity": "ai_task.fast"}
AUTO = {"auto_request_videos": True, "video_request_labels": "Deer, wild turkeys"}


async def pass_time(hass, freezer, minutes=1.0):
    """Let some time pass."""
    freezer.tick(timedelta(minutes=minutes, seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


def subject(kind="animal", name="white-tailed deer", score=0.95, genus="odocoileus"):
    """What the classifier server says about a picture."""
    taxonomy = {"class": "mammalia", "genus": genus if kind == "animal" else ""}
    detections = [] if kind == "blank" else [{"label": kind, "confidence": 0.9}]
    return {
        "kind": kind,
        "common_name": name,
        "score": score,
        "taxonomy": taxonomy,
        "detections": detections,
    }


@pytest.fixture
def server(aioclient_mock):
    """A classifier server; set what it answers with `photo` and `clip`."""

    class Server:
        def health(self, **kwargs):
            aioclient_mock.get("http://server:8765/health", **kwargs)

        def photo(self, answer):
            aioclient_mock.post("http://server:8765/v1/classify", json=answer)

        def clip(self, answer, frame=FRAME):
            answer = {**answer, "frame_jpeg": base64.b64encode(frame).decode()}
            aioclient_mock.post("http://server:8765/v1/classify_video", json=answer)

    fake = Server()
    fake.health(json={"status": "ok", "version": "0.2.1"})
    return fake


@pytest.fixture
def classified(hass):
    """Classified events."""
    events = []
    hass.bus.async_listen("tactacam_reveal_media_classified", lambda e: events.append(e.data))
    return events


async def test_automatic_request(hass, setup, reveal, archive, known, freezer, server, classified):
    """A deer photo's clip is requested, archived next to it, and adds a second animal."""
    known()
    server.photo(subject())
    await setup({**SERVER, **AUTO}, entry_id="entry")
    item = reveal.add("CAM1", ago(minutes=1), 7)
    await pass_time(hass, freezer, 5)
    assert reveal.requests == [item["photoId"]]
    server.clip(subject(name="coyote", genus="canis"))
    reveal.videos = [video("CAM1", ago(minutes=0), 7)]
    await pass_time(hass, freezer)
    folder = "Back_Field/coyote-deer/"
    assert files(archive) == [folder + archived(item), folder + archived(item, "_video.mp4")]
    assert [(e["media_type"], e["labels"], e["notify"]) for e in classified] == [
        ("photo", ["deer"], True),
        ("video", ["coyote", "deer"], True),
    ]
    today = hass.states.get("sensor.back_field_sightings_today")
    assert today.state == "1"
    assert (today.attributes["deer"], today.attributes["coyote"]) == (1, 1)
    assert hass.states.get("sensor.tactacam_reveal_video_requests").state == "0"


async def test_clip_with_nothing_new_is_quiet(
    hass, setup, reveal, archive, known, freezer, server, classified
):
    """No second alert when the clip only shows what the photo showed, or a quiet animal."""
    known()
    server.photo(subject())
    await setup({**SERVER, **AUTO, "notify_cooldown_minutes": 0}, entry_id="entry")
    reveal.add("CAM1", ago(minutes=1), 7)
    await pass_time(hass, freezer, 5)
    server.clip(
        {**subject(), "frames": [subject(), subject(name="eastern gray squirrel", genus="sciurus")]}
    )
    reveal.videos = [video("CAM1", ago(minutes=0), 7)]
    await pass_time(hass, freezer)
    assert classified[1]["labels"] == ["deer", "squirrel"]
    assert (classified[1]["notify"], classified[1]["suppressed"]) == (False, "only quiet labels")


async def test_person_in_other_frames(
    hass, setup, reveal, archive, known, freezer, server, classified
):
    """Every sampled frame counts, not only the most telling one."""
    known()
    server.photo(subject("blank", "blank"))
    server.clip(
        {
            **subject(name="domestic dog", genus="canis"),
            "frames": [
                {"kind": "blank", "common_name": "blank", "score": 0.99},
                {"kind": "human", "common_name": "human", "score": 0.95},
                {"kind": "animal", "common_name": "domestic dog", "score": 0.95},
            ],
        }
    )
    await setup(SERVER, entry_id="entry")
    reveal.add("CAM1", ago(minutes=1), 7)
    reveal.videos = [video("CAM1", ago(minutes=0), 7)]
    await pass_time(hass, freezer, 5)
    assert classified[-1]["category"] == "dog-human"
    assert classified[-1]["notify"] is True


async def test_photo_sorted_while_its_clip_is_next(
    hass, setup, reveal, archive, known, freezer, server, classified
):
    """The photo takes the clip along just before it is read: it is still classified."""
    known()
    server.photo(subject("blank", "blank"))
    server.clip(subject(name="coyote", genus="canis"))
    entry = await setup(SERVER, entry_id="entry")
    look = entry.runtime_data.classifier.async_local_clip
    tries = []

    async def moved_away_first(relative):
        tries.append(relative)
        if len(tries) == 1:
            raise FileNotFoundError(relative)
        return await look(relative)

    entry.runtime_data.classifier.async_local_clip = moved_away_first
    reveal.add("CAM1", ago(minutes=1), 7)
    reveal.videos = [video("CAM1", ago(minutes=0), 7)]
    await pass_time(hass, freezer, 5)
    assert len(tries) == 2
    assert classified[-1]["category"] == "coyote"


async def test_photo_sorted_during_the_download(
    hass, setup, reveal, archive, known, freezer, server
):
    """The clip follows its photo, and the original photo is never overwritten."""
    known()
    server.clip(subject(name="domestic dog", genus="canis"))
    server.photo(subject(score=0.4))
    entry = await setup(SERVER, entry_id="entry")
    item = reveal.add("CAM1", ago(minutes=1), 7)
    await pass_time(hass, freezer, 5)
    assert files(archive) == [f"Back_Field/uncertain/{archived(item)}"]

    async def sort(url):
        if ".mp4" in url:
            await entry.runtime_data.review.async_sort("fox", f"Back_Field/{archived(item)}")

    reveal.before_download = sort
    reveal.videos = [video("CAM1", ago(minutes=0), 7)]
    await pass_time(hass, freezer, 5)
    folder = "Back_Field/fox/"
    assert files(archive) == [folder + archived(item), folder + archived(item, "_video.mp4")]
    assert (archive / folder / archived(item)).read_bytes() == JPEG


async def test_clip_without_photo(hass, setup, reveal, archive, known, freezer, server):
    """A clip of an unknown photo gets one of its frames as a photo."""
    known()
    server.clip(subject())
    await setup(SERVER, entry_id="entry")
    # Taken around the upload, but its number says that it is another photo.
    other = reveal.add("CAM1", ago(minutes=1), 8)
    server.photo(subject("blank", "blank"))
    clip = video("CAM1", ago(minutes=0), 7)
    reveal.videos = [clip]
    await pass_time(hass, freezer, 5)
    assert clip["videoId"] not in "".join(files(archive))  # Its photo may still come.
    await pass_time(hass, freezer, 5)
    found = files(archive)
    assert f"Back_Field/falsepositives/{archived(other)}" in found
    [photo] = [f for f in found if f.endswith("_photo.jpg") and clip["videoId"] in f]
    assert photo.startswith("Back_Field/deer/")
    assert (archive / photo).read_bytes() == FRAME
    assert photo.replace("_photo.jpg", "_video.mp4") in found


async def test_empty_clip_says_nothing_about_its_photo(hass, setup, reveal, archive, server):
    """Earlier photos wait for 'Sort now'; the deer may just have left before the clip."""
    server.clip(subject("blank", "blank"))
    item, other = reveal.add("CAM1", ago(days=3), 7), reveal.add("CAM1", ago(days=2), 8)
    reveal.videos = [video("CAM1", ago(days=3), 7)]
    await setup(SERVER)
    assert files(archive) == sorted(
        f"Back_Field/{name}"
        for name in (archived(item), archived(item, "_video.mp4"), archived(other))
    )


async def test_adding_the_integration_again(hass, setup, reveal, archive, server, freezer):
    """Known clips are not stored twice."""
    server.photo(subject())
    server.clip(subject())
    item = reveal.add("CAM1", ago(days=40), 7)
    alone = video("CAM2", ago(days=30), 3)
    reveal.videos = [video("CAM1", ago(minutes=5), 7), alone]
    entry = await setup(SERVER)
    await pass_time(hass, freezer, 5)
    before = files(archive)
    assert len(before) == 4
    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    reveal.downloads.clear()
    await setup(SERVER)
    await pass_time(hass, freezer, 5)
    assert files(archive) == before
    # Only the clip that came long after its photo has to be compared.
    assert [url for url in reveal.downloads if "SYFW00007" not in url] == []
    assert item["photoId"] in "".join(before)


async def test_clips_left_behind_by_older_versions(hass, setup, reveal, archive, known, server):
    """They are put next to their photo. One without a photo is looked at once; the
    label of a photo may be from its owner and stays."""
    known()
    server.clip(subject(name="coyote", genus="canis"))
    sorted_photo, loose_photo = (photo("CAM1", ago(days=n), n) for n in (3, 4))
    for path in (
        f"deer/{archived(sorted_photo)}",
        archived(sorted_photo, "_video.mp4"),
        archived(loose_photo),
        archived(loose_photo, "_video.mp4"),
        "alone_video.mp4",
    ):
        (archive / "Back_Field" / path).parent.mkdir(parents=True, exist_ok=True)
        (archive / "Back_Field" / path).write_bytes(b"content")
    await setup(SERVER, entry_id="entry")
    folders = {path.rsplit("/", 1)[1]: path.split("/")[1:-1] for path in files(archive)}
    assert folders[archived(sorted_photo)] == ["deer"]
    assert folders[archived(sorted_photo, "_video.mp4")] == ["deer"]
    assert folders[archived(loose_photo, "_video.mp4")] == []  # Sorted with its photo later.
    assert folders["alone_video.mp4"] == ["coyote"]


async def test_second_copies_are_only_removed_on_request(hass, setup, archive, known):
    """Version 1.0 could store a clip twice. Only identical ones are offered."""
    known()
    item, stamp = photo("CAM1", ago(days=3), 7), f"{ago(days=3):%m%d%Y%H%M%S}"
    copy = f"2026-01-01_10-00-00_CAM1-{stamp}-SYFW00007"
    contents = {
        f"deer/{archived(item)}": JPEG,
        f"deer/{archived(item, '_video.mp4')}": CLIP,
        f"{copy}_video.mp4": CLIP,
        f"deer/{copy}1_photo.jpg": FRAME,  # Another number.
        f"deer/{copy}1_video.mp4": CLIP,
        f"fox/x{copy}_photo.jpg": FRAME,  # Its label would be lost.
        f"fox/x{copy}_video.mp4": CLIP,
        f"uncertain/y{copy}_photo.jpg": FRAME,
        f"uncertain/y{copy}_video.mp4": CLIP,
        f"uncertain/z{copy}_video.mp4": b"another file",
    }
    for path, content in contents.items():
        (archive / "Back_Field" / path).parent.mkdir(parents=True, exist_ok=True)
        (archive / "Back_Field" / path).write_bytes(content)
    before = files(archive)
    await setup(entry_id="entry")
    issue = ir.async_get(hass).async_get_issue("tactacam_reveal", videos.ISSUE_COPIES)
    assert issue.translation_placeholders == {"count": "2", "size": "1 MB"}
    assert files(archive) == before
    flow = await repairs.async_create_fix_flow(hass, videos.ISSUE_COPIES, None)
    flow.hass, flow.handler, flow.context = (
        hass,
        "tactacam_reveal",
        {"issue_id": videos.ISSUE_COPIES},
    )
    flow.flow_id = "flow"
    assert (await flow.async_step_init())["description_placeholders"]["count"] == "2"
    await flow.async_step_confirm({})
    assert set(before) - set(files(archive)) == {
        f"Back_Field/{copy}_video.mp4",
        f"Back_Field/uncertain/y{copy}_photo.jpg",
        f"Back_Field/uncertain/y{copy}_video.mp4",
    }


async def test_numbers_start_again(hass, setup, reveal, archive, server):
    """A new card: a clip with the number of an old photo is not taken for that photo's."""
    server.photo(subject())
    server.clip(subject())
    old = reveal.add("CAM1", ago(days=60), 7)
    reveal.videos = [video("CAM1", ago(days=50), 7)]
    entry = await setup(SERVER)
    reveal.contents["SYFW00007.mp4"] = b"quite another clip"
    reveal.videos.insert(0, video("CAM1", ago(minutes=5), 7))
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    clips = [path for path in files(archive) if path.endswith("_video.mp4")]
    assert len(clips) == 2
    kept = next(path for path in clips if archived(old, "_video.mp4") in path)
    assert (archive / kept).read_bytes() == CLIP


async def test_server_offline_at_start(
    hass, setup, reveal, archive, known, freezer, aioclient_mock, ai
):
    """A sleeping classifier computer must not make old clips new again."""
    known()
    aioclient_mock.get("http://server:8765/health", exc=TimeoutError())
    old = video("CAM1", ago(days=3), 5)
    reveal.videos = [old]
    entry = await setup({**SERVER, **AI}, entry_id="entry")
    await pass_time(hass, freezer, 5)
    before = files(archive)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await pass_time(hass, freezer, 5)
    assert files(archive) == before
    assert len(reveal.downloads) == 1


async def test_offline_server_is_not_waited_for(
    hass, setup, reveal, known, freezer, aioclient_mock, ai, classified
):
    """The AI is asked at once when the health check knows the server is off."""
    known()
    aioclient_mock.get("http://server:8765/health", exc=TimeoutError())
    await setup({**SERVER, **AI}, entry_id="entry")
    reveal.add("CAM1", ago(minutes=1), 7)
    await pass_time(hass, freezer, 5)
    assert classified[0]["source"] == "ai"
    assert not [call for call in aioclient_mock.mock_calls if call[0] == "POST"]


async def test_refused_requests_wait(hass, setup, reveal, known, freezer, server):
    """Reveal busy with another clip: ask again later instead of giving up."""
    known()
    server.photo(subject())
    reveal.refused = 1
    await setup({**SERVER, **AUTO}, entry_id="entry")
    item = reveal.add("CAM1", ago(minutes=1), 7)
    await pass_time(hass, freezer, 5)
    for _ in range(5):
        await pass_time(hass, freezer)
    assert len(reveal.requests) == 1
    state = hass.states.get("sensor.tactacam_reveal_video_requests")
    assert state.state == "1"
    assert "busy" in state.attributes["last_result"]
    reveal.refused = 0
    await pass_time(hass, freezer, 10)
    assert reveal.requests == [item["photoId"]] * 2
    state = hass.states.get("sensor.tactacam_reveal_video_requests")
    assert state.attributes["waiting_for"] == archived(item)


@pytest.mark.parametrize(
    ("error", "left"), [(RevealError("HTTP 503"), 1), (RevealRefusedError("HTTP 404"), 0)]
)
async def test_failed_requests(hass, setup, reveal, known, freezer, server, error, left):
    """An outage is waited out; a request that never works is given up."""
    known()
    server.photo(subject())
    reveal.request_error = error
    await setup({**SERVER, **AUTO}, entry_id="entry")
    reveal.add("CAM1", ago(minutes=1), 7)
    await pass_time(hass, freezer, 5)
    for _ in range(6):
        await pass_time(hass, freezer, 10)
    assert hass.states.get("sensor.tactacam_reveal_video_requests").state == str(left)


async def test_refused_request_lets_others_go_first(hass, setup, reveal, known, freezer, server):
    """A photo whose video Reveal never sends must not block the queue."""
    known()
    server.photo(subject())
    await setup({**SERVER, **AUTO}, entry_id="entry")
    reveal.refused = 1
    stuck = reveal.add("CAM1", ago(minutes=3), 7)
    await pass_time(hass, freezer, 5)
    other = reveal.add("CAM1", ago(minutes=1), 8)
    await pass_time(hass, freezer, 5)
    assert reveal.requests == [stuck["photoId"]]
    for _ in range(3):
        await pass_time(hass, freezer, 10)
    assert reveal.requests == [stuck["photoId"]] * 3 + [other["photoId"]]


async def test_queue_survives_a_reload(hass, setup, reveal, known, freezer, server):
    """The outstanding request and the queue are written down."""
    known()
    server.photo(subject())
    entry = await setup({**SERVER, **AUTO}, entry_id="entry")
    reveal.add("CAM1", ago(minutes=3), 7)
    reveal.add("CAM1", ago(minutes=1), 8)
    await pass_time(hass, freezer, 5)
    assert hass.states.get("sensor.tactacam_reveal_video_requests").state == "2"
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("sensor.tactacam_reveal_video_requests").state == "2"
    assert len(reveal.requests) == 1


async def test_clip_already_there(hass, setup, reveal, archive, known, freezer, server):
    """No request for a clip that arrived another way."""
    known()
    server.photo(subject())
    server.clip(subject())
    entry = await setup({**SERVER, **AUTO}, entry_id="entry")
    reveal.request_error = RevealError("offline")
    item = reveal.add("CAM1", ago(minutes=1), 7)
    await pass_time(hass, freezer, 5)
    assert len(entry.runtime_data.videos.queue) == 1
    reveal.request_error = None
    reveal.requests.clear()
    reveal.videos = [video("CAM1", ago(minutes=0), 7)]
    await pass_time(hass, freezer, 5)
    assert reveal.requests == []
    assert entry.runtime_data.videos.queue == []
    assert f"Back_Field/deer/{archived(item, '_video.mp4')}" in files(archive)


async def test_alert_shows_what_the_clip_saw(
    hass, setup, reveal, archive, known, freezer, server, classified, hass_client_no_auth
):
    """The photo is empty, so the alert has the telling frame of the clip instead."""
    known()
    picture = io.BytesIO()
    Image.new("RGB", (1920, 1080), "red").save(picture, "JPEG")
    server.photo(subject("blank", "blank"))
    server.clip(subject(), picture.getvalue())
    await setup(SERVER, entry_id="entry")
    reveal.add("CAM1", ago(minutes=1), 7)
    reveal.videos = [video("CAM1", ago(minutes=0), 7)]
    await pass_time(hass, freezer, 5)
    first, second = classified
    assert first["taken"] == second["taken"]
    assert datetime.fromisoformat(first["taken"]).tzinfo is not None
    assert "/thumbnail/Back_Field/" in second["image_url"]
    assert second["reason"].startswith("Local model, from the clip:")
    hass.http.register_view(gallery.ThumbnailView())
    link = second["image_url"].split("8123")[-1]
    answer = await (await hass_client_no_auth()).get(link)
    assert Image.open(io.BytesIO(await answer.read())).size == (1280, 720)


async def test_message_when_the_video_is_there(
    hass, setup, reveal, archive, known, freezer, server
):
    """Only for a video that somebody asked for; it opens the photo page."""
    known()
    server.photo(subject())
    server.clip(subject())
    entry = await setup({**SERVER, **AUTO}, entry_id="entry")
    pushes = []

    async def push(title, message, relative, **data):
        pushes.append((title, message, relative))

    entry.runtime_data.alerts._async_push = push
    items = [reveal.add("CAM1", ago(minutes=5 - n), n) for n in (1, 2)]
    await pass_time(hass, freezer, 5)
    pushes.clear()
    videos = entry.runtime_data.videos
    place = f"Back_Field/deer/{archived(items[1])}"
    reveal.videos = [video("CAM1", ago(minutes=0), 1)]  # Requested by itself.
    await pass_time(hass, freezer)
    assert pushes == []
    videos.async_request(
        {"photo_id": items[1]["photoId"], "camera_id": "CAM1", "relative": place}, by_hand=True
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    reveal.videos.insert(0, video("CAM1", ago(minutes=0), 2))
    await pass_time(hass, freezer)
    assert pushes == [("Back Field", "The video you asked for is here.", place)]


async def test_reference_photo_stays(hass, setup, reveal, archive, known, freezer, server):
    """A clip that arrives later must not make a deer of the empty scene."""
    known()
    server.clip(subject())
    item = reveal.add("CAM1", ago(minutes=9), 7)
    place = archive / "Back_Field" / "reference" / archived(item)
    place.parent.mkdir(parents=True)
    place.write_bytes(JPEG)
    await setup(SERVER, entry_id="entry")
    reveal.videos = [video("CAM1", ago(minutes=0), 7)]
    await pass_time(hass, freezer, 5)
    assert {path.split("/")[1] for path in files(archive)} == {"reference"}


async def test_every_video_without_a_classifier(hass, setup, reveal, known, freezer):
    """A blank list means every video, also when nobody sorts the photos."""
    known()
    await setup({"auto_request_videos": True}, entry_id="entry")
    reveal.add("CAM1", ago(days=2), 6)
    item = reveal.add("CAM1", ago(minutes=1), 7)
    await pass_time(hass, freezer, 5)
    assert reveal.requests == [item["photoId"]]


async def test_server_that_refuses_photos(
    hass, setup, reveal, archive, known, freezer, server, ai, aioclient_mock
):
    """A wrong token is reported instead of quietly paying for the AI."""
    known()
    aioclient_mock.post(
        "http://server:8765/v1/classify", status=401, json={"detail": "Missing token"}
    )
    await setup({**SERVER, **AI}, entry_id="entry")
    issues = ir.async_get(hass)
    for number in range(3):
        assert issues.async_get_issue("tactacam_reveal", "classifier_refuses") is None
        reveal.add("CAM1", ago(minutes=1), number)
        await pass_time(hass, freezer, 5)
    issue = issues.async_get_issue("tactacam_reveal", "classifier_refuses")
    assert issue.translation_placeholders == {"error": "HTTP 401: Missing token"}


async def test_server_comes_back(hass, setup, reveal, archive, known, freezer, aioclient_mock):
    """What waited for the server is sorted as soon as it is there again."""
    known()
    aioclient_mock.get("http://server:8765/health", exc=TimeoutError())
    await setup(SERVER, entry_id="entry")
    item = reveal.add("CAM1", ago(minutes=1), 7)
    for _ in range(3):  # The next try is in an hour.
        await pass_time(hass, freezer, 16)
    assert files(archive) == [f"Back_Field/{archived(item)}"]
    aioclient_mock.clear_requests()
    aioclient_mock.get("http://server:8765/health", json={"status": "ok"})
    aioclient_mock.post("http://server:8765/v1/classify", json=subject())
    await pass_time(hass, freezer, 1)
    assert files(archive) == [f"Back_Field/deer/{archived(item)}"]


async def test_clip_that_cannot_be_classified(
    hass, setup, reveal, archive, known, freezer, server, ai, aioclient_mock
):
    """The number of tries, and with it the AI bill, is limited."""
    known()
    aioclient_mock.post("http://server:8765/v1/classify", json=subject(score=0.3))
    aioclient_mock.post("http://server:8765/v1/classify_video", status=422)
    ai.answer = RuntimeError("cannot read this")
    await setup({**SERVER, **AI}, entry_id="entry")
    reveal.videos = [video("CAM1", ago(minutes=0), 7)]
    await pass_time(hass, freezer, 5)
    for minutes in (6, 16, 61, 241, 721, 1500, 1500):
        await pass_time(hass, freezer, minutes)
    uploads = [c for c in aioclient_mock.mock_calls if "classify_video" in str(c[1])]
    assert len(uploads) == 6


async def test_classification_off(hass, setup, reveal, archive, known, freezer, server, ai):
    """With sorting turned off, clips are only archived."""
    known()
    await setup({**SERVER, **AI, "auto_classify": False}, entry_id="entry")
    item = reveal.add("CAM1", ago(minutes=1), 7)
    reveal.videos = [video("CAM1", ago(minutes=0), 7)]
    await pass_time(hass, freezer, 5)
    await pass_time(hass, freezer, 5)
    assert files(archive) == [
        f"Back_Field/{archived(item)}",
        f"Back_Field/{archived(item, '_video.mp4')}",
    ]
    assert ai.calls == []


async def test_downloads_off(hass, setup, reveal, archive, known, freezer, server):
    """A clip asked for by hand is still fetched, and only that one."""
    known()
    server.photo(subject())
    server.clip(subject())
    entry = await setup({**SERVER, "download_videos": False}, entry_id="entry")
    item = reveal.add("CAM1", ago(minutes=1), 7)
    reveal.videos = [video("CAM1", ago(days=2), 3)]
    await pass_time(hass, freezer, 5)
    assert not [f for f in files(archive) if f.endswith(".mp4")]
    entry.runtime_data.videos.async_request(
        {
            "photo_id": item["photoId"],
            "camera_id": "CAM1",
            "relative": f"Back_Field/deer/{archived(item)}",
        },
        by_hand=True,
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    reveal.videos.insert(0, video("CAM1", ago(minutes=0), 7))
    await pass_time(hass, freezer)
    clips = [f for f in files(archive) if f.endswith(".mp4")]
    assert clips == [f"Back_Field/deer/{archived(item, '_video.mp4')}"]
