"""Watch the classifier server and the AI fallback; report problems in Repairs."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from http import HTTPStatus
from typing import Any

from aiohttp import ClientError, ClientTimeout

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util import dt as dt_util

from .const import CLASSIFIER_HEALTH_INTERVAL, CLASSIFIER_OFFLINE_ISSUE_MINUTES, DOMAIN

ISSUE_CLASSIFIER_OFFLINE = "classifier_offline"
ISSUE_CLASSIFIER_REFUSES = "classifier_refuses"
ISSUE_AI_FAILING = "ai_fallback_failing"
# One failure is a hiccup; this many in a row are a problem.
FAILURES = 3


async def async_ask_server(hass: HomeAssistant, url: str, token: str) -> dict[str, Any]:
    """The health answer of a classifier server. Raises when there is none."""
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    async with async_get_clientsession(hass).get(
        f"{url}/health", headers=headers, timeout=ClientTimeout(total=10)
    ) as response:
        response.raise_for_status()
        body = await response.json()
    if not isinstance(body, dict):
        raise ValueError("unexpected answer")
    return body


async def async_token_accepted(hass: HomeAssistant, url: str, token: str) -> bool:
    """Whether a classifier server takes photos with this token.

    Its health answer does not need the token. An empty photo is refused too,
    but only after the token was checked.
    """
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    async with async_get_clientsession(hass).post(
        f"{url}/v1/classify", data=b"", headers=headers, timeout=ClientTimeout(total=10)
    ) as response:
        return response.status not in (HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN)


class ClassifierHealth:
    """Status of the classifier server (when one is used) and of the AI Task."""

    def __init__(self, hass: HomeAssistant, url: str, token: str) -> None:
        self.hass = hass
        self.url = url
        self.token = token
        self.online: bool | None = None
        self.version: str | None = None
        self.offline_since: datetime | None = None
        self.ai_error: str | None = None
        self._ai_failures = 0
        self._refused: set[str] = set()
        self._listeners: list[Callable[[], None]] = []
        self._unsub: CALLBACK_TYPE | None = None

    @property
    def enabled(self) -> bool:
        return bool(self.url)

    @callback
    def async_add_listener(self, listener: Callable[[], None]) -> CALLBACK_TYPE:
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    def _changed(self) -> None:
        for listener in list(self._listeners):
            listener()

    @callback
    def async_start(self) -> None:
        """Check every minute. The first check is up to the caller, as a server
        that does not answer takes ten seconds to give up on."""
        if self.enabled:
            self._unsub = async_track_time_interval(
                self.hass, self.async_check, timedelta(seconds=CLASSIFIER_HEALTH_INTERVAL)
            )

    @callback
    def async_stop(self) -> None:
        """Stop checking and take back the notices: whoever starts next knows better."""
        if self._unsub:
            self._unsub()
            self._unsub = None
        for issue in (ISSUE_CLASSIFIER_OFFLINE, ISSUE_CLASSIFIER_REFUSES, ISSUE_AI_FAILING):
            ir.async_delete_issue(self.hass, DOMAIN, issue)

    async def async_check(self, _now: datetime | None = None) -> None:
        """Ask the server how it is."""
        try:
            body = await async_ask_server(self.hass, self.url, self.token)
            online = body.get("status") == "ok"
            self.version = body.get("version")
        except (ClientError, TimeoutError, OSError, ValueError):
            online = False
        now = dt_util.utcnow()
        if online:
            self.offline_since = None
            ir.async_delete_issue(self.hass, DOMAIN, ISSUE_CLASSIFIER_OFFLINE)
        else:
            self.offline_since = self.offline_since or now
            if now - self.offline_since >= timedelta(minutes=CLASSIFIER_OFFLINE_ISSUE_MINUTES):
                self._report(ISSUE_CLASSIFIER_OFFLINE, {"url": self.url})
        if online != self.online:
            self.online = online
            self._changed()

    @callback
    def async_server_result(self, name: str, refusal: str | None) -> None:
        """Report a server that is there but takes no photos, for example because
        of a wrong token. All of them would silently go to the AI."""
        if refusal is None:
            self._refused.clear()
            ir.async_delete_issue(self.hass, DOMAIN, ISSUE_CLASSIFIER_REFUSES)
            return
        self._refused.add(name)  # By name: one damaged photo is tried repeatedly.
        if len(self._refused) >= FAILURES:
            self._report(ISSUE_CLASSIFIER_REFUSES, {"error": refusal})

    @callback
    def async_ai_result(self, ok: bool, error: str | None) -> None:
        """Track the AI Task; raise a Repairs issue while it keeps failing."""
        if ok:
            self._ai_failures = 0
            ir.async_delete_issue(self.hass, DOMAIN, ISSUE_AI_FAILING)
            if self.ai_error is not None:
                self.ai_error = None
                self._changed()
            return
        self._ai_failures += 1
        self.ai_error = (error or "unknown error")[:300]
        if self._ai_failures >= FAILURES:
            self._report(ISSUE_AI_FAILING, {"error": self.ai_error})
        self._changed()

    def _report(self, issue: str, placeholders: dict[str, str]) -> None:
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            issue,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=issue,
            translation_placeholders=placeholders,
        )
