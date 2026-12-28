"""Decide what is in a photo or clip: local model first, AI Task for the rest."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
import logging
from pathlib import Path
from typing import Any

from aiohttp import ClientConnectionError, ClientError, ClientResponse, ClientTimeout

from homeassistant.components.ffmpeg import get_ffmpeg_manager
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .archive import archive_location, camera_of, camera_reference
from .const import (
    CLASSIFIER_BUILT_IN,
    CLASSIFIER_SERVER,
    CONF_ADMIN1_REGION,
    CONF_AI_INSTRUCTIONS,
    CONF_AI_TASK_ENTITY,
    CONF_AI_TASK_ENTITY_STRONG,
    CONF_CAMERAS,
    CONF_CLASSIFIER_TOKEN,
    CONF_CLASSIFIER_URL,
    CONF_COUNTRY,
    CONF_LABEL_ALIASES,
    CONF_MIN_SCORE,
    CONF_SCENE_NOTES,
    DEFAULT_LABEL_ALIASES,
    DEFAULT_MIN_SCORE,
    DOMAIN,
    classifier_mode,
)
from .labels import (
    COMMON_LABELS,
    FALSE_POSITIVES,
    GENERIC_LABELS,
    GENUS_NAMES,
    UNCERTAIN,
    category_folder,
    common_name,
    is_bird,
    is_unsure,
    parse_aliases,
    renamed,
    split_labels,
)
from .local_model import LocalModel, ModelError
from .speciesnet.places import country_code, region_code

_LOGGER = logging.getLogger(__name__)

# A blank verdict is only trusted when no detection is even this likely.
BLANK_MAX_DETECTION = 0.2
# A person or animal the detector is this sure of counts, whatever else is there.
MIN_DETECTION = 0.5
AI_TIMEOUT = 180

AI_INSTRUCTIONS = """\
The first image is from a motion-triggered trail camera named {camera}. Most \
triggers are false alarms from wind, sunlight or shadows, so be skeptical. Only \
report a person or animal when its body is clearly visible with recognizable \
features such as a head, eyes, legs, fur, feathers or shell pattern. Rocks, \
stumps, logs, wood chips, leaves, holes and shadows are not animals, and do not \
guess at animals that could be hidden in a hole or shadow.{reference}{scene}{hint}

Set category to the kinds of people, animals and vehicles visible, as lowercase \
singular common names (for example human, dog, deer, turtle, squirrel, bird, \
raccoon), each kind once, joined by hyphens in alphabetical order, such as \
dog-human. Write a name of several words with underscores, such as mountain_lion. \
Use human for any person and vehicle for any car, truck, tractor, ATV or bike. If \
nothing of this is visible, set category to falsepositives. Set confidence to high \
only when every subject is unmistakable, otherwise medium or low. An empty scene is \
high confidence falsepositives. Set subject to a short description and reason to \
one sentence explaining it.{extra}"""

AI_STRUCTURE = {
    "category": {
        "description": "Hyphen-joined subjects such as dog-human, or falsepositives.",
        "required": True,
        "selector": {"text": {}},
    },
    "confidence": {
        "description": "One of high, medium or low.",
        "required": True,
        "selector": {"text": {}},
    },
    "subject": {
        "description": "Short identification, such as person, deer, dog, or nothing.",
        "required": True,
        "selector": {"text": {}},
    },
    "reason": {
        "description": "One concise sentence explaining the decision.",
        "required": True,
        "selector": {"text": {}},
    },
}


class NotClassifiedError(Exception):
    """Nobody could look at the file right now; it is worth trying again."""


class NotReadyError(NotClassifiedError):
    """The built-in model is still being set up: wait, this is not a failure."""


class RefusedError(NotClassifiedError):
    """The local model has a problem at the moment and looks at nothing."""


@dataclass
class Classification:
    """What is in a photo or clip, and how that was decided."""

    category: str
    labels: list[str] = field(default_factory=list)
    notify: bool = False
    subject: str = ""
    reason: str = ""
    source: str = "none"
    confidence: str = "low"
    # Wider names of labels, such as {"robin": "bird"}, for the alert lists.
    groups: dict[str, str] = field(default_factory=dict)
    local: dict[str, Any] | None = None
    ai_calls: int = 0

    def as_dict(self) -> dict[str, Any]:
        """The parts that are announced and stored."""
        data = asdict(self)
        del data["local"]
        return data

    @property
    def is_sighting(self) -> bool:
        return self.category not in (FALSE_POSITIVES, UNCERTAIN)


def _text(value: Any) -> str:
    """Flatten an AI field that may come back wrapped, e.g. {"result": "deer"}."""
    if isinstance(value, dict):
        return " ".join(_text(v) for v in value.values())
    if isinstance(value, (list, tuple)):
        return ", ".join(_text(v) for v in value)
    return "" if value is None else str(value)


class MediaClassifier:
    """Decides which folder an archived photo belongs in."""

    def __init__(
        self, hass: HomeAssistant, options: dict[str, Any], model: LocalModel | None = None
    ) -> None:
        self.hass = hass
        mode = classifier_mode(options)
        self.model = model if mode == CLASSIFIER_BUILT_IN else None
        self.url = ""
        if mode == CLASSIFIER_SERVER:
            self.url = (options.get(CONF_CLASSIFIER_URL) or "").rstrip("/")
        self.token = options.get(CONF_CLASSIFIER_TOKEN) or ""
        self.country = (options.get(CONF_COUNTRY) or hass.config.country or "").strip().upper()
        self.region = (options.get(CONF_ADMIN1_REGION) or "").strip().upper()
        self.min_score = float(options.get(CONF_MIN_SCORE, DEFAULT_MIN_SCORE))
        self.ai_entity = options.get(CONF_AI_TASK_ENTITY) or ""
        self.ai_entity_strong = options.get(CONF_AI_TASK_ENTITY_STRONG) or ""
        self.ai_extra = options.get(CONF_AI_INSTRUCTIONS) or ""
        self.scene_notes = {
            folder: (camera.get(CONF_SCENE_NOTES) or "").strip()
            for folder, camera in (options.get(CONF_CAMERAS) or {}).items()
        }
        self.aliases = parse_aliases(options.get(CONF_LABEL_ALIASES, DEFAULT_LABEL_ALIASES))
        # Called with (ok, error message) after each AI Task attempt, and with
        # (file name, error message or None) after each answer of the server.
        self.on_ai_result: Callable[[bool, str | None], None] | None = None
        self.on_server_result: Callable[[str, str | None], None] | None = None
        # Whether the server answered its last health check (None: not known).
        self.server_online: Callable[[], bool | None] = lambda: None
        # Keep the load modest. Separate, so that a slow AI provider does not
        # hold up photos the local model can settle.
        self._local_slots = asyncio.Semaphore(2)
        self._ai_slots = asyncio.Semaphore(2)

    @property
    def enabled(self) -> bool:
        """Whether anything is set up that can classify."""
        return self.has_local or self.has_ai

    @property
    def has_local(self) -> bool:
        return self.model is not None or bool(self.url)

    @property
    def has_ai(self) -> bool:
        return bool(self.ai_entity or self.ai_entity_strong)

    # ---------------------------------------------------------------- photos

    async def async_classify(self, relative: str) -> Classification:
        """Classify a photo.

        `notify` here only means "this is a sighting"; per-camera rules and
        cooldowns are applied by the coordinator. Raises NotClassifiedError
        when neither the local model nor the AI could be asked.
        """
        local, problem = await self._async_local_photo(relative)
        return await self._async_decide(relative, local, problem)

    async def async_ask_ai(self, relative: str) -> Classification:
        """One AI opinion on a photo, preferring the stronger entity."""
        entity = self.ai_entity_strong or self.ai_entity
        if not entity:
            raise ValueError("No AI Task entity is set")
        return _finish(await self._async_ai_tracked(entity, relative, None))

    async def _async_decide(
        self,
        picture: str | None,
        local: dict[str, Any] | None,
        problem: Exception | None,
        medium: str = "photo",
    ) -> Classification:
        """Take the local model's answer if it is sure, else ask the AI."""
        if local is not None and (decided := self._decide_local(local, medium)):
            return _finish(decided)
        if picture and self.has_ai and not isinstance(problem, NotReadyError):
            try:
                result = await self._async_ai_opinions(picture, local)
                if medium != "photo":
                    result.reason = f"From the {medium}: {result.reason}"
                return _finish(result)
            except Exception as err:
                if local is None:
                    raise NotClassifiedError(f"{problem or 'AI Task'}; {err}") from err
                raise NotClassifiedError(str(err)) from err
        if local is None:
            raise problem or NotClassifiedError("Nothing is set up that could look at it")
        return Classification(
            category=UNCERTAIN,
            source="local",
            local=local,
            subject=local.get("common_name") or "",
            confidence=f"{local.get('score') or 0:.2f}",
            reason=(
                f"The local model was not confident about the {medium}."
                if local.get("whole", True)
                else "The photo did not arrive completely."
            ),
        )

    # ----------------------------------------------------------- local model

    async def _async_local_photo(
        self, relative: str
    ) -> tuple[dict[str, Any] | None, Exception | None]:
        """(answer of the local model, or why there is none)."""
        path = await self._async_path(relative)
        if self.model:
            return await self._async_built_in(self.model.async_photo(path, *self._place()))
        if self.url:
            return await self._async_server(path, "/v1/classify", "image/jpeg", 60)
        return None, None

    async def async_local_clip(
        self, relative: str
    ) -> tuple[dict[str, Any] | None, Exception | None]:
        """The local model's answer for a clip, from several of its frames.

        It includes `frame_jpeg`, the most telling frame as base64.
        """
        path = await self._async_path(relative)
        if self.model:
            ffmpeg = get_ffmpeg_manager(self.hass).binary
            return await self._async_built_in(self.model.async_clip(path, ffmpeg, *self._place()))
        if self.url:
            return await self._async_server(path, "/v1/classify_video", "video/mp4", 300)
        return None, None

    async def _async_path(self, relative: str) -> Path:
        """Where a file is. It must exist: a photo that somebody moved is no
        reason to think that the classifier has a problem."""
        _, root = archive_location(self.hass)
        path = root / relative
        if not await self.hass.async_add_executor_job(path.is_file):
            raise FileNotFoundError(relative)
        return path

    async def async_decide_clip(
        self, local: dict[str, Any] | None, problem: Exception | None, frame: str | None
    ) -> Classification:
        """Decide a clip from the local answer; ask the AI about its most
        telling frame (an archived JPEG) when the local model is not sure."""
        return await self._async_decide(frame, local, problem, "clip")

    def _place(self) -> tuple[str | None, str | None]:
        """Country and state in the codes that the built-in model knows."""
        country = country_code(self.country)
        return country, region_code(self.region) if country == "USA" else None

    async def _async_built_in(self, call: Any) -> tuple[dict[str, Any] | None, Exception | None]:
        if not self.model.ready:
            call.close()
            if self.model.failed:
                return None, RefusedError(f"Built-in model: {self.model.error}")
            return None, NotReadyError("The built-in model is still being set up")
        try:
            return await call, None
        except ModelError as err:
            _LOGGER.warning("Built-in model: %s", err)
            return None, NotClassifiedError(f"Built-in model: {err}")

    async def _async_server(
        self, path: Path, endpoint: str, content_type: str, timeout: int
    ) -> tuple[dict[str, Any] | None, Exception | None]:
        if self.server_online() is False:  # Checked every minute.
            return None, RefusedError("The classifier server is offline")
        content = await self.hass.async_add_executor_job(path.read_bytes)
        params = {"country": self.country, "admin1_region": self.region}
        headers = {"Content-Type": content_type}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        try:
            async with (
                self._local_slots,
                async_get_clientsession(self.hass).post(
                    f"{self.url}{endpoint}",
                    data=content,
                    params={key: value for key, value in params.items() if value},
                    headers=headers,
                    timeout=ClientTimeout(total=timeout, connect=10),
                ) as response,
            ):
                # It is there, so this is no outage but a matter of its settings.
                refusal = await _refusal(response) if response.status >= 400 else None
                answer = None if refusal else await response.json()
            if not refusal and not isinstance(answer, dict):
                refusal = "unexpected answer"
        except ClientConnectionError as err:
            _LOGGER.debug("The classifier server cannot be reached: %s", err)
            return None, RefusedError(f"Classifier server: {err or type(err).__name__}")
        except (ClientError, TimeoutError, OSError, ValueError) as err:
            reason = str(err) or type(err).__name__
        else:
            if self.on_server_result:
                self.on_server_result(path.name, refusal)
            if refusal is None:
                return answer, None
            reason = refusal
        _LOGGER.warning("The classifier server did not classify %s: %s", path.name, reason)
        return None, NotClassifiedError(f"Classifier server: {reason}")

    def label_for(self, subject: dict[str, Any]) -> str | None:
        """Turn a SpeciesNet answer into a short label, or None if too vague."""
        name = (subject.get("common_name") or "").lower()
        if subject.get("kind") in ("blank", "unknown") or name in ("", "unknown", "no cv result"):
            return None
        if own := renamed(name, self.aliases):
            return own
        if name in ("human", "vehicle", "bird"):
            return name
        genus = (subject.get("taxonomy") or {}).get("genus") or ""
        short = common_name(name)
        if name.endswith(" species"):
            short = GENUS_NAMES.get(genus or name.removesuffix(" species"))
        elif not genus and ("taxonomy" in subject or short not in GENERIC_LABELS):
            # Only a family or less. The server names the other frames of a clip
            # without their taxonomy: there the name itself has to be known.
            return None
        return (renamed(short, self.aliases) or category_folder(short)) if short else None

    def frame_showing(self, local: dict[str, Any] | None, labels: set[str]) -> float | None:
        """The second of a clip at which one of these is seen, unless its most telling
        frame already shows it."""

        def shows(frame: dict[str, Any]) -> bool:
            return any(
                self.label_for(subject) in labels and (subject.get("score") or 0) >= self.min_score
                for subject in frame.get("subjects") or [frame]
            )

        if not local or shows(local):
            return None
        frames = (f for f in local.get("frames") or [] if isinstance(f, dict) and "time" in f)
        return next((frame["time"] for frame in frames if shows(frame)), None)

    def _main_animal_unnamed(self, local: dict[str, Any]) -> bool:
        """Whether only animals that are harder to make out than another one have a name."""
        named, unnamed = [0.0], [0.0]
        for subject in local.get("subjects") or []:
            if subject.get("kind") == "animal":
                sure = self.label_for(subject) and (subject.get("score") or 0) >= self.min_score
                (named if sure else unnamed).append(subject.get("confidence") or 0)
        return max(unnamed) >= MIN_DETECTION and max(unnamed) > max(named) > 0

    def _decide_local(self, local: dict[str, Any], medium: str) -> Classification | None:
        """The local model's verdict, or None when it is not sure enough."""
        # A clip's answer lists its frames, a photo's its animals and people.
        frames = [f for f in local.get("frames") or [] if isinstance(f, dict)] or [local]
        labels: dict[str, float] = {}
        groups: dict[str, str] = {}
        for frame in (local, *frames):
            for subject in frame.get("subjects") or [frame]:
                score = subject.get("score") or 0
                label = self.label_for(subject)
                if label is None or score < self.min_score:
                    continue
                labels[label] = max(score, labels.get(label, 0))
                aves = (subject.get("taxonomy") or {}).get("class") == "aves"
                if is_bird(label) or (aves and label not in COMMON_LABELS):
                    groups[label] = "bird"
        seen = _detected(local)
        name, score = local.get("common_name") or "", local.get("score") or 0
        prefix = "Local model" if medium == "photo" else f"Local model, from the {medium}"
        base = {"source": "local", "local": local, "confidence": f"{score:.2f}"}
        ignored = labels.pop(FALSE_POSITIVES, None)  # An alias such as "vehicle=none".
        if labels:
            person, vehicle = (renamed(n, self.aliases) or n for n in ("human", "vehicle"))
            if seen["human"] >= MIN_DETECTION and person != FALSE_POSITIVES:
                labels.setdefault(person, seen["human"])
            only_people = not labels.keys() - {person, vehicle}
            if only_people and seen["animal"] >= MIN_DETECTION and self.has_ai:
                return None  # There is also an animal, which only the AI can name.
            if medium == "photo" and self.has_ai and self._main_animal_unnamed(local):
                return None  # A name for something fainter says little about it.
            best = f"{name} ({score:.0%})" if self.label_for(local) in labels else ""
            others = ", ".join(sorted(labels))
            return Classification(
                category=category_folder(labels),
                labels=sorted(labels),
                subject=name if len(labels) == 1 and best else others.replace("_", " "),
                reason=f"{prefix}: {best if len(labels) == 1 and best else others}.",
                groups=groups,
                **base,
            )
        if ignored or (
            score >= self.min_score
            and local.get("whole", True)  # The animal can be in the part that is missing.
            and max(seen.values()) < BLANK_MAX_DETECTION
            and all(frame.get("kind") == "blank" for frame in (local, *frames))
        ):
            return Classification(
                category=FALSE_POSITIVES,
                subject=name if ignored else "nothing",
                reason=f"{prefix}: {name} ({score:.0%}).",
                **base,
            )
        return None

    # -------------------------------------------------------------------- AI

    async def _async_ai_opinions(
        self, relative: str, local: dict[str, Any] | None
    ) -> Classification:
        """Ask the AI, and the stronger one when the first is unsure or fails."""
        entities = [e for e in dict.fromkeys((self.ai_entity, self.ai_entity_strong)) if e]
        first: Classification | None = None
        for entity in entities:
            last = entity == entities[-1]
            try:
                result = await self._async_ai_tracked(entity, relative, local)
            except Exception:
                if not last:
                    continue
                if first is None:
                    raise
                return first  # An unsure answer is better than none.
            if first is not None:
                result.ai_calls += first.ai_calls
            sure = result.category != UNCERTAIN and (
                result.confidence == "high" or result.category != FALSE_POSITIVES
            )
            if sure or last:
                return result
            first = result
        raise NotClassifiedError("No AI Task entity is set")

    async def _async_ai_tracked(
        self, entity_id: str, relative: str, local: dict[str, Any] | None
    ) -> Classification:
        try:
            async with self._ai_slots, asyncio.timeout(AI_TIMEOUT):
                result = await self._async_ai(entity_id, relative, local)
        except FileNotFoundError:
            raise
        except Exception as err:
            if self.on_ai_result:
                self.on_ai_result(False, f"{entity_id}: {err or type(err).__name__}")
            raise
        if self.on_ai_result:
            self.on_ai_result(True, None)
        return result

    async def _async_ai(
        self, entity_id: str, relative: str, local: dict[str, Any] | None
    ) -> Classification:
        _, root = archive_location(self.hass)
        camera_folder = camera_of(relative)
        references, scene_file = await self.hass.async_add_executor_job(
            camera_reference, root, camera_folder
        )
        scene = self.scene_notes.get(camera_folder) or scene_file
        hint = ""
        if local and local.get("kind") != "blank":
            score = local.get("score") or 0
            sure = "not specific enough" if score >= self.min_score else "with low confidence"
            hint = (
                f" A local wildlife model suggested '{local.get('common_name')}' "
                f"({score:.0%}, {sure}); verify it yourself."
            )
        instructions = AI_INSTRUCTIONS.format(
            camera=camera_folder.replace("_", " "),
            reference=(
                " The following image(s) are reference photos of the same scene with "
                "nothing in it. Anything that also appears in a reference is "
                "background; only report people, animals and vehicles that are not in it."
                if references
                else ""
            ),
            scene=f" Scene notes: {scene}" if scene else "",
            hint=hint,
            extra=f"\n\n{self.ai_extra}" if self.ai_extra else "",
        )
        response = await self.hass.services.async_call(
            "ai_task",
            "generate_data",
            {
                "entity_id": entity_id,
                "task_name": "Classify trail camera photo",
                "instructions": instructions,
                "structure": AI_STRUCTURE,
                "attachments": [
                    {
                        "media_content_id": f"media-source://{DOMAIN}/{path}",
                        "media_content_type": (
                            "image/png" if path.lower().endswith(".png") else "image/jpeg"
                        ),
                    }
                    for path in [relative, *references]
                ],
            },
            blocking=True,
            return_response=True,
        )
        data = (response or {}).get("data")
        _LOGGER.debug("AI Task result for %s: %r", relative, data)
        nothing_detected = bool(local) and max(_detected(local).values()) < BLANK_MAX_DETECTION
        return self._read_ai(data, nothing_detected)

    def _read_ai(self, data: Any, nothing_detected: bool) -> Classification:
        """Turn an AI answer into a verdict; anything doubtful goes to review."""
        if not isinstance(data, dict):
            data = {}
        elif "category" not in data and len(data) == 1:
            inner = next(iter(data.values()))  # The whole answer came back wrapped.
            data = inner if isinstance(inner, dict) else data
        answer = _text(data.get("category")).strip()
        confidence = _text(data.get("confidence")).strip().lower() or "low"
        names = split_labels(answer)
        labels = split_labels(answer, self.aliases, short=True)
        result = Classification(
            category=category_folder(labels),
            labels=labels,
            subject=_text(data.get("subject")),
            reason=_text(data.get("reason")),
            source="ai",
            confidence=confidence,
            groups={label: "bird" for label in labels if is_bird(label)},
            ai_calls=1,
        )
        doubtful = (
            not answer
            # A sentence instead of names, such as "no sign of a deer".
            or any(name.count("_") > 3 for name in names)
            or len(result.category) > 80
            or any(is_unsure(label) for label in labels)
            or not (
                confidence == "high"
                # Two who are only fairly sure that nothing is there will do.
                or (not labels and nothing_detected and confidence == "medium")
            )
        )
        if doubtful:
            result.category, result.labels = UNCERTAIN, []
            result.reason = result.reason or "The AI gave no usable answer."
        return result


async def _refusal(response: ClientResponse) -> str:
    """Why the server refuses a request, in its own words if it has any."""
    try:
        detail = (await response.json(content_type=None))["detail"]
    except (ClientError, ValueError, KeyError, TypeError):
        detail = response.reason
    return f"HTTP {response.status}: {detail}"[:200]


def _detected(local: dict[str, Any]) -> dict[str, float]:
    """How sure the local model's detector is of each kind, in any frame."""
    seen = {"animal": 0.0, "human": 0.0, "vehicle": 0.0}
    for frame in (local, *(local.get("frames") or [])):
        for detection in (frame.get("detections") or []) if isinstance(frame, dict) else []:
            kind = detection.get("label")
            if kind in seen:
                seen[kind] = max(seen[kind], detection.get("confidence") or 0)
    return seen


def _finish(result: Classification) -> Classification:
    result.notify = result.is_sighting
    return result
