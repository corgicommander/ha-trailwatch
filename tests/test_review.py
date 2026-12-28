"""The review queue and the commands of the card and the photo page."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from pathlib import Path

import pytest

from homeassistant.exceptions import HomeAssistantError

from custom_components.tactacam_reveal.archive import PHOTO, move_to_category
from custom_components.tactacam_reveal.photo_page import async_register_websocket

from .conftest import ago
from .fakes import JPEG, archived, files, photo

STRONG = {"ai_task_entity": "ai_task.fast", "ai_task_entity_strong": "ai_task.strong"}


@pytest.fixture
def waiting(archive: Path):
    """Three photos to review, newest first."""
    items = [photo("CAM1", ago(hours=n), 10 - n) for n in (1, 2, 3)]
    folder = archive / "Back_Field" / "uncertain"
    folder.mkdir(parents=True)
    for item in items:
        (folder / archived(item)).write_bytes(JPEG)
    return [archived(item) for item in items]


@pytest.fixture
def ws(hass, hass_ws_client):
    """Send a command and return its answer."""

    async def connect(token=None):
        async_register_websocket(hass)
        client = await hass_ws_client(hass, token) if token else await hass_ws_client(hass)

        async def send(command, file, **data):
            await client.send_json_auto_id(
                {"type": f"tactacam_reveal/{command}", "camera": "Back_Field", "file": file, **data}
            )
            return await client.receive_json()

        return send

    return connect


def details(hass):
    """The state behind the review card."""
    return hass.states.get("sensor.tactacam_reveal_review_details")


async def press(hass, entity_id, domain="button", service="press", **data):
    """Use one of the review entities."""
    await hass.services.async_call(domain, service, {"entity_id": entity_id, **data}, blocking=True)
    await hass.async_block_till_done()


async def test_review_with_entities(hass, setup, archive, waiting):
    """Step, sort by list, by text and as empty."""
    await setup()
    assert details(hass).state == "1 of 3"
    assert details(hass).attributes["file"] == waiting[0]
    await press(hass, "button.tactacam_reveal_review_skip")
    assert details(hass).attributes["file"] == waiting[1]
    await press(
        hass, "select.tactacam_reveal_review_sort_as", "select", "select_option", option="deer"
    )
    await press(
        hass, "text.tactacam_reveal_review_new_label", "text", "set_value", value="Mountain lion"
    )
    await press(hass, "button.tactacam_reveal_review_empty")
    assert files(archive) == sorted(
        [
            f"Back_Field/deer/{waiting[1]}",
            f"Back_Field/mountain_lion/{waiting[2]}",
            f"Back_Field/falsepositives/{waiting[0]}",
        ]
    )
    assert details(hass).state == "Nothing to review"
    assert "mountain_lion" in details(hass).attributes["labels"]


async def test_label_without_letters(hass, setup, archive, waiting):
    """A typing error is not 'empty'."""
    await setup()
    with pytest.raises(HomeAssistantError, match="name of an animal"):
        await press(hass, "text.tactacam_reveal_review_new_label", "text", "set_value", value="?!")
    assert len(list((archive / "Back_Field/uncertain").iterdir())) == 3


async def test_undo(hass, setup, archive, waiting):
    """The last sorting can be taken back, once."""
    entry = await setup()
    await press(hass, "button.tactacam_reveal_review_empty")
    last = details(hass).attributes["last_sorted"]
    assert last == {
        "file": waiting[0],
        "title": "Empty (false positives)",
        "by": "hand",
        "camera_folder": "Back_Field",
    }
    await entry.runtime_data.review.async_undo()
    await hass.async_block_till_done()
    assert details(hass).attributes["file"] == waiting[0]
    assert details(hass).state == "1 of 3"
    assert details(hass).attributes["last_sorted"] is None
    with pytest.raises(ValueError, match="nothing to undo"):
        await entry.runtime_data.review.async_undo()


async def test_ai_answer_goes_to_the_right_photo(hass, setup, archive, waiting, ai):
    """Skipping while the AI thinks must not file another photo."""
    entry = await setup(STRONG)
    review = entry.runtime_data.review
    ai.says("raccoon")

    async def skip():
        assert details(hass).attributes["asking_ai"] is True
        review.step(1)
        assert details(hass).attributes["asking_ai"] is False
        with pytest.raises(ValueError, match="still looking"):
            await review.async_ask_ai()

    ai.before_answer = skip
    await press(hass, "button.tactacam_reveal_review_ask_ai")
    assert [call["entity_id"] for call in ai.calls] == ["ai_task.strong"]
    assert f"Back_Field/raccoon/{waiting[0]}" in files(archive)
    assert details(hass).attributes["file"] == waiting[1]
    assert details(hass).attributes["last_sorted"]["by"] == "ai"


async def test_ai_error_clears_the_card(hass, setup, waiting, ai):
    """After an error the photo is no longer shown as being looked at."""
    await setup(STRONG)
    ai.answer = RuntimeError("overloaded")
    with pytest.raises(HomeAssistantError, match="overloaded"):
        await press(hass, "button.tactacam_reveal_review_ask_ai")
    assert details(hass).attributes["asking_ai"] is False


async def test_unsure_ai_leaves_a_note(hass, setup, archive, waiting, ai):
    """An unsure answer is shown, and the photo stays."""
    await setup(STRONG)
    ai.says("fox", "medium")
    await press(hass, "button.tactacam_reveal_review_ask_ai")
    assert details(hass).attributes["guess"] == "fox"
    assert details(hass).attributes["decided_by"] == "ai"
    assert len(list((archive / "Back_Field/uncertain").iterdir())) == 3


async def test_sorting_exactly_one_photo(hass, setup, archive, waiting, ws):
    """The card names the photo, so a double tap files it twice, not the next one."""
    await setup()
    send = await ws()
    answers = [await send("sort", waiting[0], label="deer") for _ in range(2)]
    assert [a["success"] for a in answers] == [True, True]
    assert answers[0]["result"] == {"category": "Deer", "folder": "deer"}
    assert details(hass).attributes["file"] == waiting[1]
    assert details(hass).state == "1 of 2"


async def test_page_and_undo(hass, setup, archive, waiting, ws):
    """The photo page shows where a photo is, and its label can be changed."""
    await setup()
    send = await ws()
    result = (await send("photo", waiting[1]))["result"]
    assert result["category"] == "Needs review"
    assert result["video"] == "available"
    assert result["can_edit"] is True
    assert "/uncertain/" in result["photo_url"]
    assert result["download_name"].startswith("Back Field 20")
    assert (result["camera"], result["camera_name"]) == ("Back_Field", "Back Field")
    await send("sort", waiting[1], label="red fox")
    result = (await send("photo", waiting[1]))["result"]
    assert (result["category"], result["folder"]) == ("Red fox", "red_fox")
    wrong = await send("review", waiting[0], action="undo")
    assert wrong["error"]["message"] == "Something else was sorted in the meantime"
    assert (await send("review", waiting[1], action="undo"))["success"]
    assert details(hass).attributes["file"] == waiting[1]


def test_two_who_sort_the_same_photo(archive) -> None:
    """The classifier and a person in the same moment: the person wins."""
    camera = archive / "Back_Field"
    camera.mkdir(parents=True)

    def model(name):
        with suppress(FileNotFoundError):  # It notices that somebody else was faster.
            move_to_category(archive, name, "deer", follow=False)

    with ThreadPoolExecutor(2) as pool:
        for number in range(200):
            name = f"Back_Field/{number}{PHOTO}"
            (archive / name).write_bytes(JPEG)
            by_model = pool.submit(model, name)
            moved = pool.submit(move_to_category, archive, name, "fox").result()
            by_model.result()
            assert (archive / moved).is_file(), number


async def test_ai_that_has_not_seen_the_video(hass, setup, archive, waiting, ai):
    """It finds nothing in the photo. The doubt may have been about the video."""
    folder = archive / "Back_Field" / "uncertain"
    (folder / waiting[0].replace("_photo.jpg", "_video.mp4")).write_bytes(b"clip")
    entry = await setup(STRONG)
    review = entry.runtime_data.review
    ai.says("falsepositives")
    for name in waiting[:2]:
        await review.async_ask_ai(f"Back_Field/uncertain/{name}")
    assert [path for path in review.items if waiting[1] in path] == []
    assert review.items[0].endswith(waiting[0])
    assert "has not seen the video" in review.note(waiting[0])["reason"]


async def test_label_from_a_page_opened_earlier(hass, setup, archive):
    """It names the clip, which has got a frame as its photo since then."""
    stem = "Back_Field/deer/2026-12-20_10-00-00_CAM1-12202026100000-SYFW00007"
    (archive / stem).parent.mkdir(parents=True)
    for ending in ("_photo.jpg", "_video.mp4"):
        (archive / f"{stem}{ending}").write_bytes(JPEG)
    entry = await setup()
    await entry.runtime_data.review.async_sort("raccoon", f"{stem}_video.mp4")
    assert {path.split("/")[1] for path in files(archive)} == {"raccoon"}


async def test_photo_that_is_gone(hass, setup, archive, waiting, ws):
    """A deleted photo gives a clear message and leaves the queue."""
    await setup()
    send = await ws()
    (archive / "Back_Field/uncertain" / waiting[0]).unlink()
    answer = await send("sort", waiting[0], label="deer")
    assert answer["error"]["message"] == "This photo is no longer in the archive"
    assert details(hass).state == "1 of 2"


@pytest.mark.parametrize("file", ["../../secret.jpg", "..", "a/b.jpg", "x?.jpg"])
async def test_no_way_out_of_the_archive(hass, setup, archive, waiting, ws, file):
    """Only plain file names are accepted."""
    (archive.parent / "secret.jpg").write_bytes(b"private")
    await setup()
    send = await ws()
    assert (await send("photo", file))["error"]["code"] == "not_found"
    assert not (await send("sort", file, label="deer"))["success"]


async def test_request_video(hass, setup, reveal, waiting, ws):
    """Asked for by hand: it goes first and shows its state."""
    await setup()
    send = await ws()
    result = await send("request_video", waiting[2])
    assert result["result"]["video"] in ("waiting", "requested")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(reveal.requests) == 1
    assert (await send("photo", waiting[2]))["result"]["video"] == "requested"


async def test_read_only_user(hass, setup, archive, waiting, ws, hass_read_only_access_token):
    """A guest can look, but not sort, request or spend."""
    await setup()
    send = await ws(hass_read_only_access_token)
    result = (await send("photo", waiting[0]))["result"]
    assert result["can_edit"] is False
    for command, data in (
        ("sort", {"label": "deer"}),
        ("review", {"action": "ask_ai"}),
        ("request_video", {}),
    ):
        assert (await send(command, waiting[0], **data))["error"]["code"] == "unauthorized"
    assert len(files(archive)) == 3


async def test_refresh_while_skipping(hass, setup, waiting):
    """A refresh in the background does not undo a skip."""
    entry = await setup()
    review = entry.runtime_data.review
    task = hass.async_create_task(review.async_refresh())
    await asyncio.sleep(0)
    review.step(1)
    await task
    assert details(hass).attributes["file"] == waiting[1]


async def test_photo_that_is_there_twice(hass, setup, archive, ws):
    """The sorted copy counts: it has the label and the clip."""
    item = photo("CAM1", ago(hours=1), 1, clip=True)
    name = archived(item)
    camera = archive / "Back_Field"
    for folder in ("", "reference", "turtle"):
        (camera / folder).mkdir(parents=True, exist_ok=True)
        (camera / folder / name).write_bytes(JPEG)
    (camera / "turtle" / archived(item, "_video.mp4")).write_bytes(b"clip")
    await setup()
    answer = (await (await ws())("photo", name))["result"]
    assert (answer["folder"], answer["video"]) == ("turtle", "downloaded")
    (camera / "turtle" / name).unlink()
    answer = (await (await ws())("photo", name))["result"]
    assert (answer["folder"], answer["photo_url"] is None) == (None, False)
