"""Client for the private web API behind the Reveal web portal."""

from __future__ import annotations

import asyncio
from http import HTTPStatus
import os
from typing import Any

from aiohttp import ClientError, ClientResponse, ClientTimeout
from botocore import UNSIGNED
from botocore.config import Config
from botocore.exceptions import ClientError as CognitoError
from pycognito import Cognito
from pycognito.exceptions import ForceChangePasswordException, MFAChallengeException

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import API_BASE, AWS_REGION, CLIENT_ID, USER_AGENT, USER_POOL_ID

# Answers of the sign-in service that a retry cannot fix. Everything else
# (no internet, overload, maintenance) says nothing about the password.
_REJECTED = {
    "NotAuthorizedException",
    "PasswordResetRequiredException",
    "UserNotConfirmedException",
    "UserNotFoundException",
}
# "Password attempts exceeded" has the code of a wrong password, but passes.
_LOCKED = {"LimitExceededException", "TooManyFailedAttemptsException", "TooManyRequestsException"}
_TIMEOUT = ClientTimeout(total=60, connect=15)
# Clips are 10 to 20 MB and can arrive slowly.
_DOWNLOAD_TIMEOUT = ClientTimeout(total=300, connect=15, sock_read=60)


class RevealError(Exception):
    """Reveal could not be reached or gave an unusable answer."""


class RevealAuthenticationError(RevealError):
    """Reveal rejected the account's email or password."""


class RevealLockedError(RevealError):
    """Too many wrong passwords; signing in is blocked for a while."""


class RevealRefusedError(RevealError):
    """Reveal understood a request and will not carry it out."""


class RevealApi:
    """One Reveal account."""

    def __init__(self, hass: HomeAssistant, username: str, password: str) -> None:
        self._hass = hass
        self._username = username
        self._password = password
        self._cognito: Cognito | None = None
        # Set when the password is wrong: trying it again and again would only
        # lock the account. A new password comes with a new client.
        self._rejected: RevealAuthenticationError | None = None
        # One login or token refresh at a time across concurrent requests.
        self._auth_lock = asyncio.Lock()

    # --------------------------------------------------------------- sign-in

    def _authenticate_sync(self) -> None:
        # boto3 otherwise probes the EC2 metadata address while constructing
        # its client. Reveal authentication does not use instance credentials.
        os.environ.setdefault("AWS_EC2_METADATA_DISABLED", "true")
        cognito = Cognito(
            USER_POOL_ID,
            CLIENT_ID,
            username=self._username,
            user_pool_region=AWS_REGION,
            botocore_config=Config(
                signature_version=UNSIGNED,
                connect_timeout=15,
                read_timeout=30,
                retries={"max_attempts": 1},
            ),
        )
        cognito.authenticate(self._password)
        self._cognito = cognito

    async def async_authenticate(self) -> None:
        """Sign in with the account's email and password."""
        if self._rejected:
            raise self._rejected
        try:
            await self._hass.async_add_executor_job(self._authenticate_sync)
        except (ForceChangePasswordException, MFAChallengeException) as err:
            self._rejected = RevealAuthenticationError(
                "Reveal asks for a new password or a second sign-in step"
            )
            raise self._rejected from err
        except CognitoError as err:
            code = err.response.get("Error", {}).get("Code")
            if code in _LOCKED or "attempts exceeded" in str(err).lower():
                raise RevealLockedError(f"Unable to sign in: {err}") from err
            if code in _REJECTED:
                self._rejected = RevealAuthenticationError(str(err))
                raise self._rejected from err
            raise RevealError(f"Unable to sign in: {err}") from err
        except Exception as err:  # pycognito passes on errors of several libraries.
            raise RevealError(f"Unable to sign in: {type(err).__name__}: {err}") from err

    async def _async_token(self, rejected: str | None = None) -> str:
        """A valid access token; `rejected` is one Reveal no longer accepts."""
        async with self._auth_lock:
            cognito = self._cognito
            if cognito is None or not cognito.access_token or cognito.access_token == rejected:
                await self.async_authenticate()
            else:
                try:
                    await self._hass.async_add_executor_job(cognito.check_token)
                except Exception:  # The refresh token ran out: sign in again.
                    await self.async_authenticate()
            assert self._cognito is not None
            return self._cognito.access_token

    # -------------------------------------------------------------- requests

    async def _async_request(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        """The "response" part of an API answer."""
        token = await self._async_token()
        try:
            status, payload = await self._async_send(method, path, token, **kwargs)
            if status == HTTPStatus.UNAUTHORIZED:
                token = await self._async_token(rejected=token)
                status, payload = await self._async_send(method, path, token, **kwargs)
        except (ClientError, TimeoutError, ValueError) as err:
            raise RevealError(f"{path}: {type(err).__name__}: {err}") from err
        if status in (
            HTTPStatus.BAD_REQUEST,
            HTTPStatus.FORBIDDEN,
            HTTPStatus.NOT_FOUND,
            HTTPStatus.CONFLICT,
        ):
            raise RevealRefusedError(f"{path}: HTTP {status}")
        if status >= HTTPStatus.BAD_REQUEST:
            raise RevealError(f"{path}: HTTP {status}")
        response = payload.get("response") if isinstance(payload, dict) else None
        if not isinstance(response, dict):
            raise RevealError(f"{path}: unexpected answer")
        return response

    async def _async_send(
        self, method: str, path: str, token: str, **kwargs: Any
    ) -> tuple[int, Any]:
        async with async_get_clientsession(self._hass).request(
            method,
            f"{API_BASE}/{path}",
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/json",
                "Reveal-User-Agent": USER_AGENT,
            },
            timeout=_TIMEOUT,
            **kwargs,
        ) as response:
            return response.status, await _json(response)

    async def async_cameras(self) -> list[dict[str, Any]]:
        """The account's cameras."""
        response = await self._async_request("GET", "cameras", params={"size": 100, "page": 0})
        if not isinstance(response.get("cameras"), list):
            # Not the same as "no cameras": entities must not disappear.
            raise RevealError("cameras: no camera list in the answer")
        return [camera for camera in _items(response, "cameras") if camera.get("cameraId")]

    async def async_recent_media(
        self, camera_id: str, size: int = 100, page: int = 0
    ) -> list[dict[str, Any]]:
        """A camera's photos, newest first."""
        params: dict[str, Any] = {"size": size, "cameraIds": camera_id}
        if page:
            params["page"] = page
        return _items(await self._async_request("GET", "photos/v2", params=params), "photos")

    async def async_videos(self, page: int = 0, size: int = 50) -> list[dict[str, Any]]:
        """Uploaded videos, newest first. Reveal only uploads requested videos."""
        params = {"page": page, "size": size}
        return _items(await self._async_request("GET", "videos", params=params), "videos")

    async def async_request_video(self, photo_id: str) -> int:
        """Ask the camera to upload the video behind a photo; return how many
        requests Reveal refused (0 means accepted)."""
        response = await self._async_request(
            "POST", "photos/batchVideoRequest", json={"photoIds": [photo_id]}
        )
        return int(response.get("videosRefused") or 0)

    async def async_image(self, url: str) -> bytes:
        """Download a photo or clip.

        Errors name only the status: the link itself gives access to the file.
        """
        try:
            async with async_get_clientsession(self._hass).get(
                url, timeout=_DOWNLOAD_TIMEOUT
            ) as response:
                if response.status >= HTTPStatus.BAD_REQUEST:
                    raise RevealError(f"download failed: HTTP {response.status}")
                content = await response.read()
        except (ClientError, TimeoutError) as err:
            raise RevealError(f"download failed: {type(err).__name__}") from err
        if not content:
            raise RevealError("download failed: empty file")
        return content


async def _json(response: ClientResponse) -> Any:
    if response.status >= HTTPStatus.BAD_REQUEST:
        return None
    return await response.json()


def _items(response: dict[str, Any], key: str) -> list[dict[str, Any]]:
    return [item for item in response.get(key) or [] if isinstance(item, dict)]
