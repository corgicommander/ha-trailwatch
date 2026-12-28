"""Decisions from the local model's and the AI's answers."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from custom_components.tactacam_reveal.classifier import MediaClassifier, NotClassifiedError

from .conftest import ago
from .fakes import JPEG, archived, photo

BOTH = {"ai_task_entity": "ai_task.fast", "ai_task_entity_strong": "ai_task.strong"}


def classifier(hass, **options) -> MediaClassifier:
    """A classifier with the given options."""
    return MediaClassifier(hass, options)


def animal(name, score=0.95, genus="g", cls="mammalia", **more):
    """One animal the way SpeciesNet names it."""
    taxonomy = {"class": cls, "genus": genus}
    return {"kind": "animal", "common_name": name, "score": score, "taxonomy": taxonomy, **more}


HUMAN = {"kind": "human", "common_name": "human", "score": 0.9, "taxonomy": {}}
BLANK = {"kind": "blank", "common_name": "blank", "score": 0.97, "taxonomy": {}}


@pytest.mark.parametrize(
    ("answer", "category"),
    [
        (animal("white-tailed deer"), "deer"),
        (animal("eastern gray squirrel"), "squirrel"),
        (animal("eastern cottontail"), "rabbit"),
        (animal("black-tailed prairie dog"), "prairie_dog"),
        (animal("odocoileus species", genus="odocoileus"), "deer"),
        (animal("canis species", genus="canis"), None),
        (animal("cervidae family", genus=""), None),
        (animal("white-tailed deer", score=0.7), None),
        (animal("bird", genus="", cls="aves"), "bird"),
        (HUMAN, "human"),
        (BLANK, "falsepositives"),
        ({**BLANK, "whole": False}, None),
        ({**animal("white-tailed deer"), "whole": False}, "deer"),
        ({**BLANK, "score": 0.6}, None),
        ({**BLANK, "detections": [{"label": "animal", "confidence": 0.3}]}, None),
        ({"kind": "unknown", "common_name": "unknown", "score": 0.9}, None),
        # The server's top answer plus a person the detector saw.
        (
            animal("domestic dog", detections=[{"label": "human", "confidence": 0.8}]),
            "dog-human",
        ),
        # The built-in model names everything in the photo.
        (
            {**HUMAN, "subjects": [HUMAN, animal("domestic dog"), animal("coyote", score=0.3)]},
            "dog-human",
        ),
        (
            {**animal("wild turkey"), "subjects": [animal("wild turkey"), animal("wild turkey")]},
            "turkey",
        ),
    ],
)
def test_local_decisions(hass, answer, category) -> None:
    """What the local model is trusted with."""
    decided = classifier(hass)._decide_local(answer, "photo")
    assert (decided.category if decided else None) == category


@pytest.mark.parametrize(
    ("aliases", "name", "category"),
    [
        ("woodchuck=groundhog", "woodchuck", "groundhog"),
        ("groundhog=whistle pig", "woodchuck", "woodchuck"),
        ("white-tailed deer=whitetail", "white-tailed deer", "whitetail"),
        ("puma=cougar", "puma", "cougar"),
        ("", "puma", "mountain_lion"),
        ("deer=mule_deer", "white-tailed deer", "mule_deer"),
        ("human=neighbour", "human", "neighbour"),
        ("black-and-white warbler=zebra bird", "black-and-white warbler", "zebra_bird"),
        ("vehicle=none", "vehicle", "falsepositives"),
    ],
)
def test_own_names(hass, aliases, name, category) -> None:
    """The user's name wins, also over the built-in synonyms."""
    names = classifier(hass, label_aliases=aliases)
    answer = {**HUMAN, "common_name": name} if name in ("human", "vehicle") else animal(name)
    answer["detections"] = [{"label": "human", "confidence": 0.9}] if name == "human" else []
    assert names._decide_local(answer, "photo").category == category
    if " " in name or "-" in name:
        return
    # The AI and a person typing the same name end up in the same folder.
    answer = {"category": name, "confidence": "high"}
    assert names._read_ai(answer, False).category == category


def test_frames_named_by_the_server(hass) -> None:
    """It leaves out what kind of animal it is, so only known names count."""
    frames = [
        {"kind": "animal", "common_name": name, "score": 0.95, "time": 1.0}
        for name in ("coyote", "black-tailed jackrabbit", "cervidae family", "animal")
    ]
    answer = {**animal("white-tailed deer"), "frames": frames}
    assert classifier(hass)._decide_local(answer, "clip").labels == ["coyote", "deer"]


async def test_photo_that_did_not_arrive_completely(hass, picture) -> None:
    """The animal can be in the part that is missing, so it is not called empty."""

    async def answer(path, country, region):
        return {**BLANK, "whole": False}

    model = SimpleNamespace(ready=True, async_photo=answer)
    names = MediaClassifier(hass, {"classifier": "built_in"}, model)
    result = await names.async_classify(picture)
    assert (result.category, result.reason) == (
        "uncertain",
        "The photo did not arrive completely.",
    )


def test_person_with_unnamed_animal(hass) -> None:
    """The server names only one subject: the AI is asked for the other one."""
    answer = {**HUMAN, "detections": [{"label": "animal", "confidence": 0.9}]}
    assert classifier(hass)._decide_local(answer, "photo").category == "human"
    assert classifier(hass, **BOTH)._decide_local(answer, "photo") is None


def test_only_a_fainter_animal_has_a_name(hass) -> None:
    """The AI is asked what the main one is."""
    main = animal("animal", score=0.66, genus="", cls="", confidence=0.66)
    bird = animal("bird", score=0.82, genus="", cls="aves", confidence=0.41)
    answer = {**main, "subjects": [main, bird]}
    assert classifier(hass)._decide_local(answer, "photo").category == "bird"
    assert classifier(hass, **BOTH)._decide_local(answer, "photo") is None
    clear = {**bird, "confidence": 0.9}
    answer = {**clear, "subjects": [clear, main]}
    assert classifier(hass, **BOTH)._decide_local(answer, "photo").category == "bird"


def test_birds_belong_to_a_group(hass) -> None:
    """So that 'bird' in an alert list also means robins."""
    decided = classifier(hass)._decide_local(animal("american robin", cls="aves"), "photo")
    assert (decided.labels, decided.groups) == (["robin"], {"robin": "bird"})
    decided = classifier(hass)._decide_local(animal("wild turkey", cls="aves"), "photo")
    assert (decided.labels, decided.groups) == (["turkey"], {})
    answer = {"category": "blue jay-turkey-turkey vulture", "confidence": "high"}
    decided = classifier(hass)._read_ai(answer, False)
    assert decided.labels == ["blue_jay", "turkey", "vulture"]
    assert decided.groups == {"blue_jay": "bird", "vulture": "bird"}


@pytest.mark.parametrize(
    ("answer", "category"),
    [
        ({"category": "dog-human", "confidence": "high"}, "dog-human"),
        ({"category": "Person", "confidence": "High "}, "human"),
        ({"category": "gray squirrel", "confidence": "high"}, "squirrel"),
        ({"category": "mountain_lion", "confidence": "high"}, "mountain_lion"),
        ({"category": "possum", "confidence": "high"}, "opossum"),
        ({"category": "deer", "confidence": "medium"}, "uncertain"),
        ({"category": "falsepositives", "confidence": "high"}, "falsepositives"),
        ({"category": "falsepositives", "confidence": "medium"}, "uncertain"),
        ({"category": "falsepositives", "confidence": "low"}, "uncertain"),
        ({"category": "false positives", "confidence": "high"}, "falsepositives"),
        ({"category": "unknown", "confidence": "high"}, "uncertain"),
        ({"category": "deer-animal", "confidence": "high"}, "uncertain"),
        ({"category": "unidentified animal", "confidence": "high"}, "uncertain"),
        ({"category": "cougar", "confidence": "high"}, "mountain_lion"),
        ({"category": "", "confidence": "high"}, "uncertain"),
        ({"confidence": "high"}, "uncertain"),
        ({"category": ["deer", "human"], "confidence": "high"}, "deer-human"),
        ({"result": {"category": "deer", "confidence": "high"}}, "deer"),
        ({"category": {"value": "deer"}, "confidence": {"value": "high"}}, "deer"),
        ({"category": "there is no sign of a deer", "confidence": "high"}, "uncertain"),
        ("deer", "uncertain"),
        (None, "uncertain"),
    ],
)
def test_reading_ai_answers(hass, answer, category) -> None:
    """Whatever comes back, a doubtful answer goes to a person, not to Empty."""
    assert classifier(hass)._read_ai(answer, False).category == category


def test_two_who_see_nothing(hass) -> None:
    """The AI may be a little unsure when the local detector saw nothing either."""
    answer = {"category": "falsepositives", "confidence": "medium"}
    assert classifier(hass)._read_ai(answer, True).category == "falsepositives"
    answer["confidence"] = "low"
    assert classifier(hass)._read_ai(answer, True).category == "uncertain"


@pytest.fixture
def picture(archive):
    """An archived photo."""
    name = f"Back_Field/{archived(photo('CAM1', ago(hours=1), 1))}"
    (archive / "Back_Field").mkdir(parents=True)
    (archive / name).write_bytes(JPEG)
    return name


@pytest.mark.parametrize(
    ("fast", "strong", "category", "asked"),
    [
        (("deer", "high"), ("fox", "high"), "deer", 1),
        (("deer", "low"), ("fox", "high"), "fox", 2),
        (("falsepositives", "low"), ("human", "high"), "human", 2),
        (("falsepositives", "medium"), ("human", "high"), "human", 2),
        (("deer", "low"), None, "uncertain", 2),
        (None, ("fox", "high"), "fox", 2),
    ],
)
async def test_second_opinion(hass, ai, picture, fast, strong, category, asked) -> None:
    """The stronger AI helps when the first is unsure or fails."""
    for entity, answer in (("ai_task.fast", fast), ("ai_task.strong", strong)):
        ai.answers[entity] = (
            RuntimeError("down")
            if answer is None
            else {"category": answer[0], "confidence": answer[1]}
        )
    result = await classifier(hass, **BOTH).async_classify(picture)
    assert result.category == category
    assert len(ai.calls) == asked


async def test_nobody_answers(hass, ai, picture) -> None:
    """That is worth another try, not a verdict."""
    ai.answer = RuntimeError("down")
    with pytest.raises(NotClassifiedError, match="down"):
        await classifier(hass, **BOTH).async_classify(picture)
    with pytest.raises(FileNotFoundError):
        await classifier(hass, **BOTH).async_classify("Back_Field/gone.jpg")


async def test_references(hass, ai, picture, archive) -> None:
    """The newest two reference photos and the notes go along."""
    import os

    folder = archive / "Back_Field" / "reference"
    folder.mkdir()
    for age, name in enumerate(("winter.png", "autumn.jpg", "summer.jpg")):
        (folder / name).write_bytes(JPEG)
        os.utime(folder / name, (1_000_000 - age, 1_000_000 - age))
    (folder / "scene.txt").write_text("The grey rock is not a turtle.")
    await classifier(hass, **BOTH).async_classify(picture)
    [call] = ai.calls
    assert [
        (a["media_content_id"].rsplit("/", 1)[-1], a["media_content_type"])
        for a in call["attachments"][1:]
    ] == [("winter.png", "image/png"), ("autumn.jpg", "image/jpeg")]
    assert "not a turtle" in call["instructions"]


async def test_references_by_date(hass, ai, picture, archive) -> None:
    """The first sync writes the newest photo first, so file times are no help."""
    names = [archived(photo("CAM1", ago(days=days), days)) for days in (2, 30, 90)]
    (archive / "Back_Field" / "reference").mkdir()
    for name in names:
        (archive / "Back_Field" / "reference" / name).write_bytes(JPEG)
    await classifier(hass, **BOTH).async_classify(picture)
    [call] = ai.calls
    sent = [a["media_content_id"].rsplit("/", 1)[-1] for a in call["attachments"][1:]]
    assert sent == names[:2]
