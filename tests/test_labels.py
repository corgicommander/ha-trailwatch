"""Animal names from people, AI answers and the model."""

from __future__ import annotations

import pytest

from custom_components.tactacam_reveal.labels import (
    COMMON_LABELS,
    category_folder,
    common_name,
    folder_name,
    is_bird,
    is_unsure,
    labels_of,
    parse_aliases,
    pretty_category,
    simplify,
    split_labels,
)


@pytest.mark.parametrize(
    ("text", "folder", "title"),
    [
        ("dog-human", "dog-human", "Dog & human"),
        ("Person, Dog", "dog-human", "Dog & human"),
        ("people and dogs", "dog-human", "Dog & human"),
        ("coyote - human", "coyote-human", "Coyote & human"),
        ("Mountain Lion", "mountain_lion", "Mountain lion"),
        ("mountain lion, deer", "deer-mountain_lion", "Deer & mountain lion"),
        ("box turtle", "box_turtle", "Box turtle"),
        ("white-tailed deer", "white_tailed_deer", "White tailed deer"),
        ("deer-red-fox", "deer-red_fox", "Deer & red fox"),
        ("Squirrels", "squirrel", "Squirrel"),
        ("foxes and wolves", "fox-wolf", "Fox & wolf"),
        ("geese", "goose", "Goose"),
        ("moose", "moose", "Moose"),
        ("walrus", "walrus", "Walrus"),
        ("albatross", "albatross", "Albatross"),
        ("лиса", "лиса", "Лиса"),
        ("category: deer", "deer", "Deer"),
        ("", "falsepositives", "Empty (false positives)"),
        ("Nothing", "falsepositives", "Empty (false positives)"),
        ("false positives", "falsepositives", "Empty (false positives)"),
        ("no animal", "falsepositives", "Empty (false positives)"),
        ("bird, cat, dog", "bird-cat-dog", "Bird, cat, dog"),
    ],
)
def test_folders_and_titles(text: str, folder: str, title: str) -> None:
    """One animal is one label, however many words its name has."""
    assert category_folder(text) == folder
    assert pretty_category(folder) == title
    # What a folder stands for survives being read again.
    assert category_folder(folder) == folder


@pytest.mark.parametrize("label", COMMON_LABELS)
def test_common_labels_stay_as_they_are(label: str) -> None:
    """The offered labels are their own folder names."""
    assert split_labels(label) == [label]


def test_aliases() -> None:
    """Aliases also match plurals and names of several words."""
    aliases = parse_aliases("eastern cottontail=rabbit, Possum = opossum, puma=mountain lion, x=")
    assert split_labels("possums", aliases) == ["opossum"]
    assert split_labels("Eastern Cottontail", aliases) == ["rabbit"]
    assert split_labels("puma", aliases) == ["mountain_lion"]
    aliases = parse_aliases("woodchuck=groundhog")
    assert split_labels("woodchucks, groundhog", aliases) == ["groundhog"]


@pytest.mark.parametrize(
    ("name", "short"),
    [
        ("eastern gray squirrel", "squirrel"),
        ("white-tailed deer", "deer"),
        ("black-tailed prairie dog", "prairie dog"),
        ("mountain lion", "mountain lion"),
        ("puma", "puma"),
    ],
)
def test_common_name(name: str, short: str) -> None:
    """A prairie dog is not a dog."""
    assert common_name(name) == short


@pytest.mark.parametrize(
    ("label", "bird"),
    [
        ("blue_jay", True),
        ("hawk", True),
        ("bluebird", True),
        ("bird", False),  # The group itself.
        ("turkey", False),  # Wanted even by those who want no birds.
        ("deer", False),
    ],
)
def test_is_bird(label: str, bird: bool) -> None:
    """The AI only gives a name, not what kind of animal that is."""
    assert is_bird(label) is bird


def test_simplify() -> None:
    """An AI's exact answer ends up in the same folder as the model's."""
    assert simplify("gray_squirrel") == "squirrel"
    assert simplify("box_turtle") == "turtle"
    assert simplify("mountain_lion") == "mountain_lion"
    assert simplify("prairie_dog") == "prairie_dog"


def test_labels_of() -> None:
    """Only sighting folders have labels."""
    assert labels_of("deer-mountain_lion") == {"deer", "mountain_lion"}
    assert labels_of("uncertain") == labels_of("falsepositives") == labels_of(None) == set()
    assert is_unsure("unknown")
    assert not is_unsure("deer")


def test_folder_name() -> None:
    """A camera can be named the way people write it."""
    titles = {"Back_Field": "North Gate", "Bob_s_Barn": "Bob's Barn"}
    assert folder_name("back field", titles) == "Back_Field"
    assert folder_name("North Gate", titles) == "Back_Field"
    assert folder_name("Bob's Barn", titles) == "Bob_s_Barn"
    assert folder_name("/", titles) is None
