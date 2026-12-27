"""Actions, buttons, media browser, diagnostics."""

from __future__ import annotations

import asyncio
import json

import pytest

from homeassistant.components import media_source
from homeassistant.core import Context
from homeassistant.exceptions import ServiceValidationError, Unauthorized
from homeassistant.setup import async_setup_component

from custom_components.tactacam_reveal.diagnostics import async_get_config_entry_diagnostics

from .conftest import ago
from .fakes import JPEG, archived, files, photo

AI = {"ai_task_entity": "ai_task.fast"}
MEDIA = "media-source://tactacam_reveal/Back_Field/"


@pytest.fixture
def loose(archive):
    """Unsorted photos of two cameras."""
    names = []
    for camera, folder in (("CAM1", "Back_Field"), ("CAM2", "Creek")):
        (archive / folder).mkdir(parents=True)
        for number in range(3):
            name = archived(photo(camera, ago(days=number + 1), number))
            (archive / folder / name).write_bytes(JPEG)
            names.append(name)
    return names


async def call(hass, name, context=None, **data):
    """Call one of the actions."""
    return await hass.services.async_call(
        "tactacam_reveal", name, data, blocking=True, return_response=True, context=context
    )


async def test_sort_media(hass, setup, archive, loose):
    """Sorting by an action, also through the ID of a clip."""
    clip = loose[0].replace("_photo.jpg", "_video.mp4")
    (archive / "Back_Field" / clip).write_bytes(b"clip")
    await setup()
    result = await call(hass, "sort_media", media_content_id=MEDIA + clip, category="Dog, person")
    assert result["category"] == "dog-human"
    assert {f"Back_Field/dog-human/{loose[0]}", f"Back_Field/dog-human/{clip}"} <= set(
        files(archive)
    )
    # The same photo is found again wherever it was sorted to.
    result = await call(hass, "relabel", media_content_id=MEDIA + loose[0], category="")
    assert result["category"] == "falsepositives"
    result = await call(hass, "set_reference", media_content_id=MEDIA + loose[0])
    assert "/reference/" in result["media_content_id"]


@pytest.mark.parametrize(
    "media_id", [MEDIA + "nothing.jpg", MEDIA + "../../../etc/passwd", "media-source://other/x"]
)
async def test_unknown_media(hass, setup, archive, loose, media_id):
    """Only files of the archive can be named."""
    await setup()
    with pytest.raises(ServiceValidationError):
        await call(hass, "sort_media", media_content_id=media_id, category="deer")


async def test_classify_media(hass, setup, archive, loose, ai):
    """One photo, without moving it."""
    await setup(AI)
    result = await call(hass, "classify_media", media_content_id=MEDIA + loose[0], sort=False)
    assert result["category"] == "deer"
    assert f"Back_Field/{loose[0]}" in files(archive)
    ai.answer = RuntimeError("no credit")
    with pytest.raises(ServiceValidationError, match="no credit"):
        await call(hass, "classify_media", media_content_id=MEDIA + loose[0])


async def test_classify_archive(hass, setup, archive, loose, ai):
    """The whole archive in the background, with a summary and a clean end."""
    await setup(AI)
    result = await call(hass, "classify_archive")
    assert result == {"queued": 6}
    await hass.async_block_till_done(wait_background_tasks=True)
    assert all("/deer/" in f for f in files(archive))
    state = hass.states.get("sensor.tactacam_reveal_photo_processing")
    assert (state.state, state.attributes["processed"]) == ("idle", 6)


@pytest.mark.parametrize("camera", ["Creek", "creek", "CREEK "])
async def test_classify_one_camera(hass, setup, archive, loose, ai, camera):
    """The camera can be named as people write it."""
    await setup(AI)
    assert await call(hass, "classify_archive", camera=camera) == {"queued": 3}
    with pytest.raises(ServiceValidationError, match="No camera named /"):
        await call(hass, "classify_archive", camera="/")


async def test_camera_with_classification_off(hass, setup, archive, loose, ai):
    """A backlog run leaves cameras alone that are switched off."""
    await setup({**AI, "cameras": {"Creek": {"classify": False}}})
    assert await call(hass, "classify_archive") == {"queued": 3}


async def test_two_runs_at_once(hass, setup, archive, loose, ai):
    """A double tap does not classify, or pay for, everything twice."""
    entry = await setup(AI)
    ai.before_answer = lambda: asyncio.sleep(0.01)
    sorter = entry.runtime_data.sorter
    results = await asyncio.gather(
        *(sorter.async_sort_archive(None, None, None, False) for _ in range(2)),
        return_exceptions=True,
    )
    assert sorted(map(str, results)) == ["6", "Photos are already being processed"]
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(ai.calls) == 6


async def test_stop_processing(hass, setup, archive, loose, ai):
    """A run can be stopped; the rest stays unsorted."""
    await setup(AI)

    async def stop():
        if len(ai.calls) == 2:
            await hass.services.async_call(
                "button",
                "press",
                {"entity_id": "button.tactacam_reveal_stop_processing"},
                blocking=True,
            )

    ai.before_answer = stop
    await call(hass, "classify_archive")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert sum("/deer/" in f for f in files(archive)) == 2
    assert hass.states.get("sensor.tactacam_reveal_photo_processing").state == "idle"


async def test_run_stops_when_nothing_works(hass, setup, archive, loose, ai):
    """Without credit there is no point in trying the whole archive."""
    await setup(AI)
    ai.answer = RuntimeError("no credit")
    await call(hass, "classify_archive")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(ai.calls) == 5
    assert len(files(archive)) == 6


async def test_hand_sorted_photos_stay(hass, setup, archive, loose, ai):
    """Classifying again respects what a person decided."""
    await setup(AI)
    await call(hass, "sort_media", media_content_id=MEDIA + loose[0], category="fox")
    assert await call(hass, "classify_archive", include_sorted=True) == {"queued": 5}
    await hass.async_block_till_done(wait_background_tasks=True)
    assert f"Back_Field/fox/{loose[0]}" in files(archive)


async def test_labels_from_before_anybody_kept_track(hass, setup, archive, loose, ai):
    """They may be from a person, so only an explicit wish replaces them."""
    folder = archive / "Back_Field"
    for name, label in zip(loose[:3], ("fox", "falsepositives", "uncertain"), strict=True):
        (folder / label).mkdir()
        (folder / name).rename(folder / label / name)
    await setup(AI, entry_id="entry")
    # What is in review was never decided.
    assert await call(hass, "classify_archive", camera="Back_Field", include_sorted=True) == {
        "queued": 1
    }
    await hass.async_block_till_done(wait_background_tasks=True)
    assert await call(hass, "classify_archive", camera="Back_Field", include_by_hand=True) == {
        "queued": 3
    }
    await hass.async_block_till_done(wait_background_tasks=True)
    assert sum(path.startswith("Back_Field/deer/") for path in files(archive)) == 3


async def test_later_labels_are_known(hass, setup, archive, loose, ai):
    """With nothing sorted at the start, the model's own labels can be redone."""
    entry = await setup(AI)
    assert await call(hass, "classify_archive") == {"queued": 6}
    await hass.async_block_till_done(wait_background_tasks=True)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert await call(hass, "classify_archive", include_sorted=True) == {"queued": 6}


async def test_photos_nobody_could_look_at(hass, setup, archive, loose, ai):
    """In review because of an outage: the next run takes them again, but not the
    ones that the AI was unsure about."""
    entry = await setup(AI)
    review = entry.runtime_data.review
    for name, source in zip(loose[:2], ("none", "ai"), strict=True):
        moved = await review._async_move(f"Back_Field/{name}", "uncertain", by="hand")
        review.async_record(moved, {"source": source})
    assert await call(hass, "classify_archive", camera="Back Field") == {"queued": 2}
    await hass.async_block_till_done(wait_background_tasks=True)
    assert f"Back_Field/deer/{loose[0]}" in files(archive)
    assert f"Back_Field/uncertain/{loose[1]}" in files(archive)


async def test_undecided_photos_save_nothing(hass, setup, archive, loose, aioclient_mock):
    """Only photos that the local model settled count as saved AI calls."""
    aioclient_mock.get("http://server:8765/health", json={"status": "ok"})
    answer = {"kind": "animal", "common_name": "coyote", "score": 0.3, "taxonomy": {}}
    aioclient_mock.post("http://server:8765/v1/classify", json=answer)
    await setup({"classifier_url": "http://server:8765"})
    await call(hass, "classify_archive")
    await hass.async_block_till_done(wait_background_tasks=True)
    state = hass.states.get("sensor.tactacam_reveal_local_classifications_this_month")
    assert (state.state, state.attributes["month_unsorted"]) == ("0", 6)


async def test_read_only_user_sorts_nothing(hass, setup, archive, loose, ai, hass_read_only_user):
    """Actions check what the buttons in the app check."""
    await setup(AI)
    context = Context(user_id=hass_read_only_user.id)
    for name, data in (("sort_media", {"category": "fox"}), ("classify_media", {})):
        with pytest.raises(Unauthorized):
            await call(hass, name, context, media_content_id=MEDIA + loose[0], **data)
    assert f"Back_Field/{loose[0]}" in files(archive)


async def test_clip_without_a_photo(hass, setup, archive, loose, ai):
    """It can be sorted by hand, but not classified as if it were a photo."""
    (archive / "Back_Field" / "alone_video.mp4").write_bytes(b"clip")
    await setup(AI)
    with pytest.raises(ServiceValidationError, match="no photo"):
        await call(hass, "classify_media", media_content_id=MEDIA + "alone_video.mp4")
    await call(hass, "sort_media", media_content_id=MEDIA + "alone_video.mp4", category="possum")
    assert "Back_Field/opossum/alone_video.mp4" in files(archive)


async def test_only_administrators_reclassify(hass, setup, loose, ai, hass_read_only_user):
    """It can re-label everything and cost money."""
    await setup(AI)
    with pytest.raises(Unauthorized):
        await call(hass, "classify_archive", Context(user_id=hass_read_only_user.id))


async def test_nothing_archived_yet(hass, setup, ai):
    """An empty archive is no error."""
    await setup(AI)
    assert await call(hass, "classify_archive") == {"queued": 0}


async def test_without_classifier(hass, setup, loose):
    """Say what is missing."""
    await setup()
    with pytest.raises(ServiceValidationError, match="built-in model"):
        await call(hass, "classify_archive")


async def test_media_browser(hass, setup, archive, loose, ai):
    """Cameras by name, folders with counts, photos by time."""
    assert await async_setup_component(hass, "media_source", {})
    await setup(AI)
    await call(hass, "classify_archive", camera="Creek")
    await hass.async_block_till_done(wait_background_tasks=True)
    root = await media_source.async_browse_media(hass, "media-source://tactacam_reveal")
    assert [c.title for c in root.children] == ["All sightings", "Back Field", "Creek"]
    creek = await media_source.async_browse_media(hass, "media-source://tactacam_reveal/Creek")
    assert [c.title for c in creek.children] == ["Deer (3)"]
    assert creek.children[0].thumbnail.endswith("_photo.jpg")
    everything = await media_source.async_browse_media(
        hass, "media-source://tactacam_reveal/__all_sightings__"
    )
    assert len(everything.children) == 3
    assert everything.children[0].title.startswith("Creek · Deer · 20")
    # A link from before the photo was sorted still works.
    item = await media_source.async_resolve_media(
        hass, f"media-source://tactacam_reveal/Creek/{loose[3]}", None
    )
    assert "/Creek/deer/" in item.url


async def test_diagnostics(hass, setup, loose, ai, aioclient_mock):
    """Nothing in it that identifies the owner or gives access."""
    aioclient_mock.get("http://bobs-mac:8765/health", exc=TimeoutError())
    entry = await setup(
        {
            **AI,
            "classifier": "server",
            "classifier_url": "http://bobs-mac:8765",
            "classifier_token": "token-1",
            "ai_instructions": "Ignore the dog of 12 Oak Lane",
            "cameras": {"Back_Field": {"scene_notes": "behind Bob's house"}},
        }
    )
    waiting = entry.runtime_data.sorter.waiting
    waiting.add("Back_Field/x_photo.jpg")
    error = OSError("File exists: '/media/Back_Field/deer', Cannot connect to host bobs-mac:8765")
    waiting.failed(*waiting.items.values(), error)
    text = json.dumps(await async_get_config_entry_diagnostics(hass, entry), default=str)
    for private in (
        "secret",
        "me@example.com",
        "356938",
        "40.1",
        "Bob",
        "Oak Lane",
        "Back",
        "Creek",
        "token-1",
    ):
        assert private not in text
    assert "reveal-pro-4-tms" in text
    assert "File exists: '<path>', Cannot connect to host <server>:8765" in text
