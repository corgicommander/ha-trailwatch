"""Stand-ins for the services around the integration."""

from __future__ import annotations

from collections.abc import Callable, Generator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
import time
from typing import Any
from unittest.mock import patch

from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse

from custom_components.tactacam_reveal.api import RevealError

API = "custom_components.tactacam_reveal.api.RevealApi"
JPEG = b"\xff\xd8 the original photo \xff\xd9"
FRAME = b"\xff\xd8 a frame of the clip \xff\xd9"
CLIP = b"an mp4 file"


def photo(camera: str, taken: datetime, number: int, *, clip: bool = True) -> dict[str, Any]:
    """A photo the way Reveal lists it."""
    kind = "V" if clip else "P"
    photo_id = f"{camera}-{taken:%m%d%Y%H%M%S}-{kind}-SYFW{number:05d}.jpg"
    return {
        "photoId": photo_id,
        "cameraId": camera,
        "photoUrl": f"https://files.example/{photo_id}?signature=secret",
        "hdPhoto": False,
    }


def video(camera: str, uploaded: datetime, number: int) -> dict[str, Any]:
    """A clip the way Reveal lists it."""
    video_id = f"{camera}-{uploaded:%m%d%Y%H%M%S}-SYFW{number:05d}"
    return {
        "videoId": video_id,
        "cameraId": camera,
        "videoTimestamp": f"{uploaded:%m%d%Y%H%M%S}",
        "videoUrl": f"https://files.example/{video_id}.mp4?signature=secret",
        "createdTimestamp": int(time.time() * 1000),
    }


def archived(item: dict[str, Any], ending: str = "_photo.jpg") -> str:
    """The name a photo gets in the archive."""
    stamp = datetime.strptime(item["photoId"].split("-")[1], "%m%d%Y%H%M%S")
    return f"{stamp:%Y-%m-%d_%H-%M-%S}_{item['photoId']}{ending}"


class FakeReveal:
    """A Reveal account. Lists are newest first, as in the real one."""

    def __init__(self) -> None:
        self.cameras = [
            {
                "cameraId": "CAM1",
                "name": "Back Field",
                "model": "reveal-pro-4-tms",
                "location": {"lat": 40.1, "lon": -75.2},
                "status": {"batteryLevel": 80, "signal": 3, "imei": "356938035643809"},
            },
            {
                "cameraId": "CAM2",
                "name": "Creek",
                "model": "reveal-pro-4-tms",
                "status": {"batteryLevel": 7, "signal": 1},
            },
        ]
        self.photos: dict[str, list[dict[str, Any]]] = {}
        self.videos: list[dict[str, Any]] = []
        self.pages = True  # Whether photos can be paged.
        self.fail_page: int | None = None  # A page that cannot be fetched now.
        self.error: Exception | None = None  # Raised by every call.
        self.broken: set[str] = set()  # Parts of links that cannot be downloaded.
        self.refused = 0
        self.request_error: Exception | None = None
        self.requests: list[str] = []
        self.downloads: list[str] = []
        self.before_download: Callable[[str], Any] | None = None
        self.contents: dict[str, bytes] = {}  # Parts of links and what they give.

    def add(self, camera: str, taken: datetime, number: int, **kwargs: Any) -> dict[str, Any]:
        """A new photo arrives."""
        item = photo(camera, taken, number, **kwargs)
        self.photos.setdefault(camera, []).insert(0, item)
        return item

    @contextmanager
    def patched(self) -> Generator[None]:
        """Replace the real client."""

        def check() -> None:
            if self.error:
                raise self.error

        async def authenticate(api: Any) -> None:
            check()

        async def cameras(api: Any) -> list[dict[str, Any]]:
            check()
            return [dict(camera) for camera in self.cameras]

        async def recent(
            api: Any, camera_id: str, size: int = 100, page: int = 0
        ) -> list[dict[str, Any]]:
            check()
            if page and page == self.fail_page:
                raise RevealError("photos/v2: HTTP 503")
            start = page * size if self.pages else 0
            return self.photos.get(camera_id, [])[start : start + size]

        async def videos(api: Any, page: int = 0, size: int = 50) -> list[dict[str, Any]]:
            check()
            return self.videos[page * size : (page + 1) * size]

        async def image(api: Any, url: str) -> bytes:
            self.downloads.append(url)
            if self.before_download and (result := self.before_download(url)):
                await result
            if any(part in url for part in self.broken):
                raise RevealError("download failed: HTTP 500")
            special = next((c for part, c in self.contents.items() if part in url), None)
            return special or (CLIP if ".mp4" in url else JPEG)

        async def request(api: Any, photo_id: str) -> int:
            self.requests.append(photo_id)
            if self.request_error:
                raise self.request_error
            return self.refused

        with (
            patch(f"{API}.async_authenticate", authenticate),
            patch(f"{API}.async_cameras", cameras),
            patch(f"{API}.async_recent_media", recent),
            patch(f"{API}.async_videos", videos),
            patch(f"{API}.async_image", image),
            patch(f"{API}.async_request_video", request),
        ):
            yield


class FakeAI:
    """The ai_task.generate_data action. Answers are per entity, or for all."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.calls: list[dict[str, Any]] = []
        self.answers: dict[str, Any] = {}
        self.answer: Any = None
        self.says("deer")
        self.before_answer: Callable[[], Any] | None = None

        async def generate(call: ServiceCall) -> dict[str, Any]:
            self.calls.append(dict(call.data))
            if self.before_answer:
                await self.before_answer()
            answer = self.answers.get(call.data["entity_id"], self.answer)
            if isinstance(answer, Exception):
                raise answer
            return {"data": answer}

        hass.services.async_register(
            "ai_task", "generate_data", generate, supports_response=SupportsResponse.ONLY
        )

    def says(self, category: str, confidence: str = "high") -> None:
        """What every entity answers from now on."""
        self.answer = {
            "category": category,
            "confidence": confidence,
            "subject": category,
            "reason": "Because.",
        }


def files(root: Path) -> list[str]:
    """Everything in the archive."""
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())
