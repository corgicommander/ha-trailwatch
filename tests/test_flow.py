"""Set-up and options pages."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from homeassistant.config_entries import SOURCE_USER
from homeassistant.data_entry_flow import FlowResultType

from custom_components.tactacam_reveal.api import (
    RevealAuthenticationError,
    RevealError,
    RevealLockedError,
)

ACCOUNT = {"username": " Me@Example.com ", "password": "secret"}
CAN_SEE = {"supported_features": 3}


@pytest.fixture(autouse=True)
def no_setup():
    """The pages are tested without starting anything."""
    package = "custom_components.tactacam_reveal"
    with (
        patch(f"{package}.async_setup_entry", return_value=True),
        patch(f"{package}.async_unload_entry", return_value=True),
    ):
        yield


async def start(hass):
    """Open the first page and sign in."""
    flow = await hass.config_entries.flow.async_init(
        "tactacam_reveal", context={"source": SOURCE_USER}
    )
    assert flow["type"] is FlowResultType.FORM
    return flow, await hass.config_entries.flow.async_configure(flow["flow_id"], dict(ACCOUNT))


async def test_two_pages_to_a_working_setup(hass, setup, reveal):
    """Sign in, confirm the built-in model, done."""
    hass.config.country = "US"
    flow, page = await start(hass)
    assert (page["step_id"], page["errors"]) == ("classifier", {})
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {"classifier": "built_in", "country": "US", "admin1_region": "texas"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {"username": "Me@Example.com", "password": "secret"}
    assert result["options"] == {"classifier": "built_in", "country": "US", "admin1_region": "TX"}
    assert result["result"].unique_id == "me@example.com"


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (RevealAuthenticationError("no"), "invalid_auth"),
        (RevealError("TimeoutError"), "cannot_connect"),
        (RevealLockedError("Password attempts exceeded"), "too_many_attempts"),
    ],
)
async def test_sign_in_problems(hass, setup, reveal, error, message):
    """The internet being down is not a wrong password."""
    reveal.error = error
    flow, page = await start(hass)
    assert page["errors"] == {"base": message}
    [email] = [k for k in page["data_schema"].schema if k == "username"]
    assert email.description["suggested_value"] == "Me@Example.com"
    reveal.error = None
    page = await hass.config_entries.flow.async_configure(flow["flow_id"], dict(ACCOUNT))
    assert page["step_id"] == "classifier"


async def test_mistakes_on_the_second_page(hass, setup, reveal):
    """Wrong region, and an AI Task that cannot see."""
    hass.states.async_set("ai_task.blind", "idle", {"supported_features": 1})
    flow, _ = await start(hass)
    page = await hass.config_entries.flow.async_configure(
        flow["flow_id"],
        {"classifier": "none", "admin1_region": "Teksas", "ai_task_entity": "ai_task.blind"},
    )
    assert page["errors"] == {
        "admin1_region": "unknown_region",
        "ai_task_entity": "ai_no_attachments",
    }


async def test_server_on_another_computer(hass, setup, reveal, aioclient_mock):
    """Only this choice asks for an address."""
    flow, _ = await start(hass)
    page = await hass.config_entries.flow.async_configure(flow["flow_id"], {"classifier": "server"})
    assert page["step_id"] == "server"
    aioclient_mock.get("http://server:8765/health", exc=TimeoutError())
    address = {"classifier_url": "http://server:8765/ "}
    page = await hass.config_entries.flow.async_configure(flow["flow_id"], dict(address))
    assert page["errors"] == {"classifier_url": "cannot_reach_classifier"}
    aioclient_mock.clear_requests()
    aioclient_mock.get("http://server:8765/health", json={"status": "ok"})
    aioclient_mock.post("http://server:8765/v1/classify", status=401)
    page = await hass.config_entries.flow.async_configure(flow["flow_id"], dict(address))
    assert page["errors"] == {"classifier_token": "invalid_token"}
    aioclient_mock.clear_requests()
    aioclient_mock.get("http://server:8765/health", json={"status": "ok"})
    aioclient_mock.post("http://server:8765/v1/classify", status=400)  # An empty photo.
    result = await hass.config_entries.flow.async_configure(flow["flow_id"], dict(address))
    assert result["options"]["classifier_url"] == "http://server:8765"


async def test_same_account_twice(hass, setup, reveal):
    """An account can only be added once."""
    await setup(unique_id="me@example.com")
    _, result = await start(hass)
    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "already_configured")


async def test_attempt_left_halfway(hass, setup, reveal):
    """It does not get in the way of the next one."""
    await start(hass)
    _, page = await start(hass)
    assert page["step_id"] == "classifier"


async def test_state_outside_the_united_states(hass, setup, reveal):
    """The model has no rules for the states of other countries."""
    flow, _ = await start(hass)
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {"classifier": "built_in", "country": "CA", "admin1_region": "Ontario"}
    )
    assert result["options"]["admin1_region"] == "Ontario"


async def test_change_password(hass, setup, reveal):
    """At any time, from the entry's menu."""
    entry = await setup({"quiet_labels": "deer"})
    page = await entry.start_reconfigure_flow(hass)
    assert page["description_placeholders"]["username"] == "me@example.com"
    result = await hass.config_entries.flow.async_configure(page["flow_id"], {"password": "new"})
    assert result["reason"] == "reconfigure_successful"
    assert entry.data == {"username": "me@example.com", "password": "new"}


async def options(hass, entry, page, *answers):
    """Go through one of the options pages; return the last result."""
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        flow["flow_id"], {"next_step_id": page}
    )
    for answer in answers:
        result = await hass.config_entries.options.async_configure(flow["flow_id"], answer)
    await hass.async_block_till_done(wait_background_tasks=True)  # It reloads.
    return result


NOTIFY = {"notify_cooldown_minutes": 15}
CLASSIFY = {"auto_classify": True, "min_score": 0.8, "ai_cost_per_call": 0.003}


async def test_lists_can_be_emptied(hass, setup, reveal):
    """An empty 'Never notify for' stays empty instead of returning to the default."""
    entry = await setup({"only_notify_labels": "deer"})
    page = await options(hass, entry, "notifications")
    fields = {str(k): k for k in page["data_schema"].schema}
    assert fields["quiet_labels"].description["suggested_value"] == "squirrel, vehicle"
    await options(hass, entry, "notifications", NOTIFY)
    assert entry.options == {"quiet_labels": "", "notify_cooldown_minutes": 15}
    await options(hass, entry, "classification", {**CLASSIFY, "classifier": "none"})
    assert entry.options["label_aliases"] == ""


async def test_hint_when_nothing_sorts(hass, setup, reveal):
    """Choosing a phone alone does not give alerts, and the page says so."""
    entry = await setup()
    assert (await options(hass, entry, "notifications"))["step_id"] == "notifications_off"
    hass.config_entries.async_update_entry(entry, options={"classifier": "built_in"})
    assert (await options(hass, entry, "notifications"))["step_id"] == "notifications"


async def test_switching_from_the_server_to_the_built_in_model(hass, setup, reveal, aioclient_mock):
    """An older setup keeps its server until another choice is made."""
    aioclient_mock.get("http://server:8765/health", exc=TimeoutError())
    entry = await setup({"classifier_url": "http://server:8765", "country": "US"})
    page = await options(hass, entry, "classification")
    [field] = [k for k in page["data_schema"].schema if k == "classifier"]
    assert field.default() == "server"
    # The page can be saved while the known server is off.
    result = await options(
        hass,
        entry,
        "classification",
        {**CLASSIFY, "classifier": "server"},
        {"classifier_url": "http://server:8765"},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    result = await options(hass, entry, "classification", {**CLASSIFY, "classifier": "built_in"})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options["classifier"] == "built_in"


async def test_cleared_field_stays_cleared_after_an_error(hass, setup, reveal):
    """An error elsewhere on the page does not bring back what was removed."""
    hass.states.async_set("ai_task.eyes", "idle", CAN_SEE)
    entry = await setup({"ai_instructions": "Ignore my dog", "ai_task_entity": "ai_task.eyes"})
    page = await options(
        hass,
        entry,
        "classification",
        {**CLASSIFY, "classifier": "none", "admin1_region": "nowhere"},
    )
    fields = {str(k): k.description for k in page["data_schema"].schema if k.description}
    assert page["errors"] == {"admin1_region": "unknown_region"}
    assert fields["ai_instructions"]["suggested_value"] is None
    assert fields["ai_task_entity"]["suggested_value"] is None


async def test_video_requests(hass, setup, reveal):
    """The second page only comes with automatic requests."""
    entry = await setup({"video_request_labels": "deer"})
    page = {
        "scan_interval": 5,
        "download_photos": True,
        "download_videos": True,
        "persistent_notifications": False,
        "false_positive_retention_days": 30,
    }
    await options(hass, entry, "downloads", {**page, "auto_request_videos": True}, {})
    assert "video_request_labels" not in entry.options
    assert entry.options["false_positive_retention_days"] == 30


async def test_country_of_three_letters(hass, setup, reveal):
    """Older versions took it as text. Saving the page must not lose it."""
    entry = await setup({"country": "USA", "ai_task_entity": "ai_task.fast"})
    hass.states.async_set("ai_task.fast", "idle", CAN_SEE)
    page = await options(hass, entry, "classification")
    [field] = [k for k in page["data_schema"].schema if k == "country"]
    assert field.description == {"suggested_value": "US"}


async def test_renamed_camera(hass, setup, reveal):
    """Its settings come under its new name."""
    entry = await setup()
    names = SimpleNamespace(folders={"CAM1": "Back_Field"}, camera_title=lambda _: "North Stand")
    entry.runtime_data = names
    page = await options(hass, entry, "cameras", {"cameras": ["Back_Field"]})
    assert page["description_placeholders"]["camera"] == "North Stand"


async def test_camera_settings(hass, setup, reveal):
    """Cameras are listed by name; settings can be removed again."""
    entry = await setup({"cameras": {"Old_Barn": {"notify": False}}})
    settings = {"use_global": False, "classify": True, "notify": False, "scene_notes": "A rock."}
    page = await options(hass, entry, "cameras")
    assert page["description_placeholders"]["customized"] == "Old Barn"
    await options(hass, entry, "cameras", {"cameras": ["Old_Barn"]}, settings)
    assert entry.options["cameras"]["Old_Barn"]["scene_notes"] == "A rock."
    await options(
        hass, entry, "cameras", {"cameras": ["Old_Barn"]}, {**settings, "use_global": True}
    )
    assert entry.options["cameras"] == {}


def test_texts() -> None:
    """Both text files are the same, and every page, field and error has one."""
    folder = Path(__file__).parents[1] / "custom_components" / "tactacam_reveal"
    text = (folder / "strings.json").read_text(encoding="utf-8")
    assert text == (folder / "translations" / "en.json").read_text(encoding="utf-8")
    assert "\\\\n" not in text
    strings = json.loads(text)
    for kind in ("config", "options"):
        for step in strings[kind]["step"].values():
            assert step["title"]
            assert set(step.get("data_description", {})) <= set(step.get("data", {}))
