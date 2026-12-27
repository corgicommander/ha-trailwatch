"""Which sightings are announced, and how."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import patch

import pytest
from pytest_homeassistant_custom_component.common import async_mock_service

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir

from custom_components.tactacam_reveal.alerts import AlertPolicy, is_fresh

from .conftest import ago

UTIL = "homeassistant.components.mobile_app.util"


def policy(hass, **options) -> AlertPolicy:
    """Alert rules with the given options."""
    return AlertPolicy(hass, options)


@pytest.mark.parametrize(
    ("quiet", "only", "labels", "announced"),
    [
        ("squirrel, vehicle", "", ["deer"], True),
        ("squirrel, vehicle", "", ["squirrel"], False),
        ("Squirrels", "", ["squirrel"], False),
        ("squirrel", "", ["deer", "squirrel"], True),
        ("", "", ["squirrel"], True),
        ("person", "", ["human"], False),
        ("", "people, mountain lion", ["human"], True),
        ("", "people, mountain lion", ["mountain_lion"], True),
        ("", "people, mountain lion", ["deer"], False),
        ("", "Gray squirrels", ["squirrel"], True),
        ("", "wild turkey, white-tailed deer", ["turkey"], True),
        ("", "hogs", ["boar"], True),
        ("", "bobwhites", ["bobwhite"], True),
        ("", "squirrel", ["gray_squirrel"], True),
        ("bird", "", ["robin"], False),
        ("", "bird", ["robin"], True),
        ("", "", [], False),
    ],
)
def test_lists(hass, quiet, only, labels, announced) -> None:
    """Lists are read the way a person means them."""
    rules = policy(hass, quiet_labels=quiet, only_notify_labels=only)
    assert rules.decide("Back_Field", labels, {"robin": "bird"})[0] is announced


def test_cameras(hass) -> None:
    """A camera's own rules replace the global ones."""
    rules = policy(
        hass,
        quiet_labels="squirrel",
        cameras={
            "Gate": {"notify": False},
            "Creek": {"quiet_labels": "none"},
            "Barn": {"only_notify_labels": "human"},
        },
    )
    assert rules.decide("Gate", ["deer"]) == (False, "notifications are off for this camera")
    assert rules.decide("Creek", ["squirrel"]) == (True, None)
    assert rules.decide("Barn", ["deer"]) == (False, "not on the notify list")
    assert rules.decide("Barn", ["human", "squirrel"]) == (True, None)


def test_cooldown(hass, freezer) -> None:
    """A burst sends one alert, but a new animal is news."""
    rules = policy(hass, notify_cooldown_minutes=15)
    assert rules.decide("Back_Field", ["deer"]) == (True, None)
    assert rules.decide("Back_Field", ["deer"]) == (False, "cooldown")
    assert rules.decide("Back_Field", ["deer", "human"]) == (True, None)
    assert rules.decide("Creek", ["deer"]) == (True, None)
    freezer.tick(timedelta(minutes=16))
    assert rules.decide("Back_Field", ["deer"]) == (True, None)


def test_age() -> None:
    """Yesterday's photos are no news; those without a time are taken as new."""
    assert is_fresh(ago(hours=20))
    assert not is_fresh(ago(hours=25))
    assert is_fresh(ago(hours=-3))
    assert is_fresh(None)


@pytest.fixture
def phones(hass):
    """Two phones, one of which is gone."""
    with (
        patch(f"{UTIL}.webhook_id_from_device_id", lambda hass, device: device),
        patch(
            f"{UTIL}.get_notify_service",
            lambda hass, webhook: "mobile_app_iphone" if webhook == "iphone" else None,
        ),
    ):
        yield async_mock_service(hass, "notify", "mobile_app_iphone")


DATA = {
    "camera_name": "Back Field",
    "category": "deer-human",
    "reason": "Local model: deer.",
    "relative": "Back_Field/deer-human/x_photo.jpg",
    "image_url": "https://ha.example/media/x.jpg",
}


async def test_message(hass, phones) -> None:
    """Title, text, picture and link; older photos say when they were taken."""
    rules = policy(hass, notify_devices=["iphone"])
    await rules.async_send(DATA, ago(minutes=2))
    taken = ago(hours=3)
    await rules.async_send(DATA, taken)
    first, second = (call.data for call in phones)
    assert first["title"] == "Back Field: Deer & human"
    assert first["message"] == "Local model: deer."
    assert first["data"]["url"] == "/tactacam-photo?camera=Back_Field&file=x_photo.jpg"
    assert first["data"]["image"] == "https://ha.example/media/x.jpg"
    assert len(first["data"]["tag"]) <= 64
    assert second["message"] == f"Taken {taken:%H:%M}. Local model: deer."


def test_named_birds_beat_their_group(hass) -> None:
    """'Never bird, only robin' means robins."""
    rules = policy(hass, quiet_labels="bird", only_notify_labels="robin")
    birds = {"robin": "bird", "jay": "bird"}
    assert rules.decide("Creek", ["robin"], birds) == (True, None)
    assert rules.decide("Creek", ["jay"], birds) == (False, "only quiet labels")


def test_cooldown_outlasts_a_reload(hass) -> None:
    """New settings must not send the same alert again."""
    first, second = policy(hass), policy(hass)
    stored = {}
    first.last_sent = second.last_sent = stored
    assert first.decide("Creek", ["deer"]) == (True, None)
    assert second.decide("Creek", ["deer"]) == (False, "cooldown")
    assert second.decide("Creek", ["deer", "fox"]) == (True, None)


async def test_phone_that_is_gone(hass, phones) -> None:
    """The other phone still gets the alert, and Repairs says what is wrong."""
    issues = ir.async_get(hass)
    await policy(hass, notify_devices=["old", "iphone"]).async_send(DATA, None)
    assert len(phones) == 1
    issue = issues.async_get_issue("tactacam_reveal", "phone_missing")
    assert issue.translation_placeholders == {"count": "1"}
    await policy(hass, notify_devices=["iphone"]).async_send(DATA, None)
    assert issues.async_get_issue("tactacam_reveal", "phone_missing") is None


async def test_push_error_is_contained(hass, phones) -> None:
    """A notification that fails does not stop anything else."""

    async def fail(call):
        raise HomeAssistantError("rate limited")

    hass.services.async_register("notify", "mobile_app_iphone", fail)
    await policy(hass, notify_devices=["iphone"]).async_send(DATA, None)
