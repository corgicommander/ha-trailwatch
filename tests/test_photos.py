"""Archiving and classifying photos as they arrive."""

from __future__ import annotations

from datetime import datetime, timedelta
from unittest.mock import patch

from botocore.exceptions import ClientError
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import CoreState
from homeassistant.helpers import issue_registry as ir

from custom_components.tactacam_reveal.api import (
    RevealApi,
    RevealAuthenticationError,
    RevealError,
)

from .conftest import ago
from .fakes import archived, files

AI = {"ai_task_entity": "ai_task.fast"}


async def poll(hass, freezer, minutes=5):
    """Let some time pass."""
    freezer.tick(timedelta(minutes=minutes, seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


@pytest.fixture
def classified(hass):
    """Classified events."""
    events = []
    hass.bus.async_listen("tactacam_reveal_media_classified", lambda e: events.append(e.data))
    return events


async def test_first_sync_is_quiet(hass, setup, reveal, archive, ai, classified):
    """Existing photos are archived without events, alerts or AI costs."""
    events = []
    hass.bus.async_listen("tactacam_reveal_new_media", events.append)
    first = reveal.add("CAM1", ago(minutes=5), 1)
    entry = await setup(AI)
    assert entry.state is ConfigEntryState.LOADED
    assert files(archive) == [f"Back_Field/{archived(first)}"]
    assert events == classified == ai.calls == []


async def test_history_beyond_the_first_page(hass, setup, reveal, archive):
    """The first sync fetches the whole history, not only the newest 100."""
    for number in range(250):
        reveal.add("CAM1", ago(hours=300 - number), number)
    await setup()
    assert len(files(archive)) == 250


async def test_api_that_cannot_page(hass, setup, reveal, archive):
    """If Reveal ignores the page number, nothing is fetched twice or for ever."""
    reveal.pages = False
    for number in range(150):
        reveal.add("CAM1", ago(hours=300 - number), number)
    await setup()
    assert len(files(archive)) == len(reveal.downloads) == 100


async def test_fetch_older_photos(
    hass, setup, reveal, archive, ai, known, hass_storage, classified
):
    """An installation from before paging can get its older photos on request."""
    for number in range(1300):
        reveal.add("CAM1", ago(hours=2000 - number), number)
    known()
    newest = [f"{item['photoId']}:photo" for item in reveal.photos["CAM1"][:100]]
    hass_storage["tactacam_reveal.entry.archive_v3"]["data"]["seen"] = newest[::-1]
    entry = await setup(AI, entry_id="entry")
    assert files(archive) == []
    assert entry.runtime_data.older_possible
    button = "button.tactacam_reveal_fetch_older_photos"
    await hass.services.async_call("button", "press", {"entity_id": button}, blocking=True)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(files(archive)) == 1200
    assert classified == ai.calls == []
    assert not entry.runtime_data.older_possible
    assert "1200 older photos" in str(
        persistent_notification._async_get_or_create_notifications(hass)
    )


async def test_older_photos_after_a_restart(hass, setup, reveal, archive, freezer):
    """A long first sync goes on where it stopped."""
    for number in range(350):
        reveal.add("CAM1", ago(hours=400 - number), number)
    reveal.fail_page = 2
    entry = await setup()
    assert len(files(archive)) == 200
    assert not entry.runtime_data.older_possible  # Nothing to offer: it is under way.
    reveal.fail_page = None
    assert await hass.config_entries.async_reload(entry.entry_id)
    await poll(hass, freezer)
    assert len(files(archive)) == 350


async def test_camera_that_leaves_during_the_search(hass, setup, reveal, freezer):
    """Its older photos are not waited for for ever."""
    for number in range(150):
        reveal.add("CAM2", ago(hours=400 - number), number)
    reveal.fail_page = 1
    entry = await setup()
    coordinator = entry.runtime_data
    assert "CAM2" in coordinator._look_back
    reveal.cameras.pop()
    await poll(hass, freezer)
    assert len(coordinator._look_back) == 0
    coordinator.async_fetch_older()


async def test_photos_deleted_in_the_app(
    hass, setup, reveal, archive, ai, known, freezer, classified
):
    """Old photos that move up the list are no news and cost nothing."""
    known()
    items = [reveal.add("CAM1", ago(days=100 - n), n) for n in range(20)]
    reveal.photos["CAM1"] = [items[19]]
    await setup(AI, entry_id="entry")
    ai.calls.clear()
    classified.clear()
    reveal.photos["CAM1"] = [items[19], *items[9::-1]]
    await poll(hass, freezer)
    assert len(files(archive)) == 11
    assert ai.calls == classified == []


async def test_many_photos_after_an_outage(hass, setup, reveal, archive, known, freezer):
    """More than a page of new photos: all of them are fetched."""
    known()
    old = reveal.add("CAM1", ago(days=30), 1)
    await setup(entry_id="entry")
    assert len(files(archive)) == 1
    for number in range(2, 200):
        reveal.add("CAM1", ago(minutes=600 - number), number)
    await poll(hass, freezer)
    assert len(files(archive)) == 199
    assert sum(old["photoId"] in url for url in reveal.downloads) == 1


async def test_new_photo_is_sorted_and_announced(
    hass, setup, reveal, archive, ai, known, freezer, classified
):
    """The normal case."""
    known()
    await setup(AI, entry_id="entry")
    item = reveal.add("CAM1", ago(minutes=1), 7)
    await poll(hass, freezer)
    assert files(archive) == [f"Back_Field/deer/{archived(item)}"]
    [event] = classified
    assert (event["category"], event["labels"], event["source"]) == ("deer", ["deer"], "ai")
    assert event["notify"] is True
    assert event["camera_name"] == "Back Field"
    assert "local" not in event
    assert hass.states.get("sensor.back_field_last_sighting").state == "Deer"
    assert hass.states.get("sensor.back_field_sightings_today").state == "1"
    assert hass.states.get("sensor.creek_sightings_today").state == "0"


async def test_ai_outage_only_delays_a_sighting(
    hass, setup, reveal, archive, ai, known, freezer, classified
):
    """A photo that could not be classified is tried again, and still announced."""
    known()
    await setup(AI, entry_id="entry")
    ai.answer = RuntimeError("overloaded")
    item = reveal.add("CAM1", ago(minutes=1), 7)
    await poll(hass, freezer)
    assert files(archive) == [f"Back_Field/{archived(item)}"]
    assert classified == []
    assert (
        hass.states.get("sensor.tactacam_reveal_photo_processing").attributes["waiting_photos"] == 1
    )
    ai.says("human")
    await poll(hass, freezer)
    assert files(archive) == [f"Back_Field/human/{archived(item)}"]
    assert classified[0]["notify"] is True


async def test_restart_while_waiting(hass, setup, reveal, archive, ai, known, freezer, classified):
    """What was waiting before a restart is classified after it."""
    known()
    entry = await setup(AI, entry_id="entry")
    ai.answer = RuntimeError("overloaded")
    item = reveal.add("CAM1", ago(minutes=1), 7)
    await poll(hass, freezer)
    assert await hass.config_entries.async_unload(entry.entry_id)
    ai.says("deer")
    freezer.tick(timedelta(minutes=10))
    await setup(entry=entry)
    assert files(archive) == [f"Back_Field/deer/{archived(item)}"]
    assert len(classified) == 1


async def test_gives_up_into_review(hass, setup, reveal, archive, ai, known, freezer, classified):
    """After a day of failures a person has to look."""
    known()
    await setup(AI, entry_id="entry")
    ai.answer = RuntimeError("no credit")
    item = reveal.add("CAM1", ago(minutes=1), 7)
    for minutes in (5, 6, 16, 61, 241, 721):
        await poll(hass, freezer, minutes)
    assert files(archive) == [f"Back_Field/uncertain/{archived(item)}"]
    assert "no credit" in classified[0]["reason"]
    assert classified[0]["notify"] is False
    calls = len(ai.calls)
    await poll(hass, freezer, 1000)
    assert len(ai.calls) == calls


async def test_reload_does_not_announce_twice(
    hass, setup, reveal, archive, ai, known, freezer, classified
):
    """Saving an option right after a photo arrived must not repeat the alert."""
    known()
    entry = await setup(AI, entry_id="entry")
    reveal.add("CAM1", ago(minutes=1), 7)
    await poll(hass, freezer)
    hass.config_entries.async_update_entry(entry, options={**AI, "notify_cooldown_minutes": 0})
    await hass.async_block_till_done(wait_background_tasks=True)
    await poll(hass, freezer)
    assert len(classified) == len(ai.calls) == 1
    assert hass.states.get("sensor.back_field_last_sighting").state == "Deer"
    assert hass.states.get("sensor.back_field_sightings_today").state == "1"


async def test_late_photos(hass, setup, reveal, archive, ai, known, freezer, classified):
    """After an outage the newest photo is announced, and old ones are not."""
    known()
    await setup(AI, entry_id="entry")
    old = reveal.add("CAM1", ago(days=3), 1)
    morning = reveal.add("CAM1", ago(minutes=50), 2)
    latest = reveal.add("CAM1", ago(minutes=6), 3)
    await poll(hass, freezer)
    result = {e["photo_id"]: (e["notify"], e["suppressed"]) for e in classified}
    assert result == {
        old["photoId"]: (False, "taken more than a day ago"),
        morning["photoId"]: (False, "cooldown"),
        latest["photoId"]: (True, None),
    }
    last = hass.states.get("image.back_field_last_sighting_photo")
    assert last is not None
    assert hass.states.get("sensor.back_field_sightings_today").state in ("1", "2")


async def test_failed_download_is_retried(hass, setup, reveal, archive, known, freezer):
    """One photo that cannot be downloaded does not hold up the others."""
    known()
    await setup(entry_id="entry")
    bad = reveal.add("CAM1", ago(minutes=3), 1)
    good = reveal.add("CAM1", ago(minutes=2), 2)
    reveal.broken = {bad["photoId"]}
    await poll(hass, freezer)
    assert files(archive) == [f"Back_Field/{archived(good)}"]
    reveal.broken = set()
    await poll(hass, freezer)
    assert len(files(archive)) == 2


async def test_renamed_camera_keeps_everything(hass, setup, reveal, archive, ai, known, freezer):
    """Folder, settings and counters stay with the camera."""
    known()
    options = {**AI, "cameras": {"Back_Field": {"classify": True, "notify": False}}}
    await setup(options, entry_id="entry")
    reveal.cameras[0]["name"] = "North Gate"
    events = []
    hass.bus.async_listen("tactacam_reveal_media_classified", lambda e: events.append(e.data))
    item = reveal.add("CAM1", ago(minutes=1), 7)
    await poll(hass, freezer)
    assert files(archive) == [f"Back_Field/deer/{archived(item)}"]
    assert events[0]["suppressed"] == "notifications are off for this camera"
    assert events[0]["camera_name"] == "North Gate"
    assert hass.states.get("sensor.back_field_last_sighting").state == "Deer"


async def test_cameras_with_the_same_name(hass, setup, reveal, archive):
    """Each camera has a folder of its own."""
    reveal.cameras[1]["name"] = "Back Field"
    reveal.add("CAM1", ago(minutes=5), 1)
    reveal.add("CAM2", ago(minutes=4), 2)
    await setup()
    assert {f.split("/")[0] for f in files(archive)} == {"Back_Field", "Back_Field_CAM2"}


async def test_new_camera_gets_entities(hass, setup, reveal, freezer):
    """A camera bought later appears by itself."""
    camera = reveal.cameras.pop()
    await setup()
    assert hass.states.get("sensor.creek_battery") is None
    reveal.cameras.append(camera)
    await poll(hass, freezer)
    assert hass.states.get("sensor.creek_battery").state == "7"
    assert hass.states.get("camera.creek") is not None


async def test_wrong_password_asks_to_sign_in_again(hass, setup, reveal, freezer):
    """A changed password can be entered without losing the settings."""
    entry = await setup({"quiet_labels": "deer"})
    reveal.error = RevealAuthenticationError("Incorrect username or password")
    await poll(hass, freezer)
    [flow] = hass.config_entries.flow.async_progress()
    assert flow["context"]["source"] == "reauth"
    reveal.error = None
    result = await hass.config_entries.flow.async_configure(flow["flow_id"], {"password": "new"})
    assert result["reason"] == "reauth_successful"
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.data["password"] == "new"
    assert entry.options == {"quiet_labels": "deer"}
    assert entry.state is ConfigEntryState.LOADED


async def test_rejected_password_is_tried_once(hass) -> None:
    """Trying it again and again would lock the account; a lock-out passes."""

    def error(text):
        return ClientError({"Error": {"Code": "NotAuthorizedException", "Message": text}}, "Auth")

    api = RevealApi(hass, "me@example.com", "secret")
    with patch.object(api, "_authenticate_sync") as login:
        login.side_effect = error("Password attempts exceeded")
        for _ in range(2):
            with pytest.raises(RevealError) as raised:
                await api.async_authenticate()
            assert not isinstance(raised.value, RevealAuthenticationError)
        login.side_effect = error("Incorrect username or password.")
        for _ in range(3):
            with pytest.raises(RevealAuthenticationError):
                await api.async_cameras()
        assert login.call_count == 3


async def test_network_trouble_is_not_a_wrong_password(hass, setup, reveal, freezer, caplog):
    """Entities become unavailable and recover; nobody is asked to sign in."""
    await setup()
    reveal.error = RevealError("cameras: TimeoutError")
    for _ in range(3):
        await poll(hass, freezer)
    assert hass.config_entries.flow.async_progress() == []
    assert hass.states.get("sensor.creek_battery").state == "unavailable"
    # Home Assistant logs one line when it starts and one when it is over.
    assert (
        len(
            [
                r
                for r in caplog.records
                if r.levelname in ("WARNING", "ERROR") and "tactacam" in r.name
            ]
        )
        == 1
    )
    reveal.error = None
    await poll(hass, freezer)
    assert hass.states.get("sensor.creek_battery").state == "7"


async def test_sorted_by_hand_meanwhile(hass, setup, reveal, archive, ai, known, freezer):
    """A person who sorts a photo while the AI looks at it wins."""
    known()
    entry = await setup(AI, entry_id="entry")
    item = reveal.add("CAM1", ago(minutes=1), 7)

    async def sort() -> None:
        ai.before_answer = None
        await entry.runtime_data.review.async_sort("fox", f"Back_Field/{archived(item)}")

    ai.before_answer = sort
    await poll(hass, freezer)
    assert files(archive) == [f"Back_Field/fox/{archived(item)}"]
    await poll(hass, freezer)
    assert files(archive) == [f"Back_Field/fox/{archived(item)}"]


async def test_counters_start_again_at_midnight(
    hass, setup, reveal, ai, known, freezer: FrozenDateTimeFactory
):
    """Yesterday's sightings are not shown as today's."""
    await hass.config.async_set_time_zone("UTC")
    freezer.move_to("2026-12-31 23:50:00")
    known()
    await setup(AI, entry_id="entry")
    reveal.add("CAM1", datetime(2026, 12, 31, 23, 49), 7)
    await poll(hass, freezer)
    state = hass.states.get("sensor.back_field_sightings_today")
    assert state.state == "1"
    assert state.attributes["last_reset"] == "2026-12-31T00:00:00+00:00"
    assert hass.states.get("sensor.tactacam_reveal_cloud_ai_calls_this_month").state == "1"
    freezer.move_to("2027-01-01 00:00:01")
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    state = hass.states.get("sensor.back_field_sightings_today")
    assert state.state == "0"
    assert state.attributes["last_reset"] == "2027-01-01T00:00:00+00:00"
    assert hass.states.get("sensor.tactacam_reveal_cloud_ai_calls_this_month").state == "0"


async def test_repairs_go_away(hass, setup, reveal, ai, known, freezer):
    """One AI error is no problem, three are, and new settings start afresh."""
    known()
    entry = await setup(AI, entry_id="entry")
    ai.answer = RuntimeError("no credit")
    reveal.add("CAM1", ago(minutes=1), 7)
    issues = ir.async_get(hass)
    await poll(hass, freezer)
    assert issues.async_get_issue("tactacam_reveal", "ai_fallback_failing") is None
    await poll(hass, freezer, 6)
    await poll(hass, freezer, 16)
    assert issues.async_get_issue("tactacam_reveal", "ai_fallback_failing") is not None
    hass.config_entries.async_update_entry(entry, options={"ai_task_entity": "ai_task.other"})
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert issues.async_get_issue("tactacam_reveal", "ai_fallback_failing") is None


async def test_remove(hass, setup, hass_storage, reveal, archive):
    """Removing the integration keeps the photos and nothing else."""
    reveal.add("CAM1", ago(minutes=5), 1)
    entry = await setup()
    assert any(key.startswith("tactacam_reveal.") for key in hass_storage)
    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert not any(key.startswith("tactacam_reveal.") for key in hass_storage)
    assert len(files(archive)) == 1


async def test_start_up_does_not_wait(hass, setup, reveal, archive, known):
    """Slow downloads must not hold up Home Assistant."""
    known()
    hass.set_state(CoreState.starting)
    reveal.add("CAM1", ago(minutes=5), 1)
    await setup(entry_id="entry")
    assert reveal.downloads == []
    hass.set_state(CoreState.running)
    hass.bus.async_fire("homeassistant_started")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(reveal.downloads) == 1
