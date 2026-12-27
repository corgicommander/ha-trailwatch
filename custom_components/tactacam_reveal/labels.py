"""Names of animals, from the model, an AI or a person, as folder names.

A label is one kind of animal: lowercase, singular, with underscores between
its words ("deer", "mountain_lion"). A category is the folder name for all
labels of a photo, joined by hyphens in alphabetical order ("dog-human").
"""

from __future__ import annotations

from collections.abc import Iterable
import re
import unicodedata

FALSE_POSITIVES = "falsepositives"
UNCERTAIN = "uncertain"
REFERENCE = "reference"
# Folders from older releases whose photos still count as unsorted.
LEGACY_FOLDERS = {"unknown"}
# Folders that are not sightings of anything.
NON_SIGHTING_FOLDERS = {FALSE_POSITIVES, UNCERTAIN, REFERENCE, *LEGACY_FOLDERS}

# Offered in the label list even before any photo was sorted into them.
COMMON_LABELS = (
    "bird", "cat", "coyote", "deer", "dog", "fox", "human", "opossum",
    "rabbit", "raccoon", "squirrel", "turkey", "turtle", "vehicle",
)  # fmt: skip

# Everyday names an AI's more exact answer ("gray squirrel") is shortened to.
GENERIC_LABELS = {
    *COMMON_LABELS,
    "armadillo", "badger", "bear", "beaver", "boar", "chicken", "chipmunk", "cow", "crow",
    "duck", "elk", "frog", "goat", "goose", "hare", "hawk", "heron", "horse", "lizard", "moose",
    "mouse", "otter", "owl", "pig", "porcupine", "sheep", "skunk", "snake", "toad", "vulture",
    "weasel", "wolf", "woodchuck",
}  # fmt: skip
# What the model means when it is only sure of the genus ("odocoileus species").
GENUS_NAMES = {
    "didelphis": "opossum",
    "gallus": "chicken",
    "lepus": "hare",
    "marmota": "woodchuck",
    "meleagris": "turkey",
    "mephitis": "skunk",
    "odocoileus": "deer",
    "procyon": "raccoon",
    "sciurus": "squirrel",
    "sylvilagus": "rabbit",
    "tamiasciurus": "squirrel",
    "ursus": "bear",
    "vulpes": "fox",
}

# The last word of these does not name the animal.
_WHOLE_NAMES = {"prairie dog", "raccoon dog", "mountain lion", "sea lion", "guinea pig"}
# Words that describe an animal and never are one: they belong to the next word.
_ADJECTIVES = {
    "american", "black", "brown", "common", "domestic", "eastern", "gray", "great", "grey",
    "mountain", "northern", "red", "southern", "striped", "virginia", "western", "white", "wild",
}  # fmt: skip
# Different names of the same thing, so that lists, answers and folders agree.
_SAME = {"person": "human", "people": "human", "man": "human", "woman": "human", "child": "human"}
_SAME |= {"puma": "mountain lion", "cougar": "mountain lion", "possum": "opossum"}
_SAME |= {"groundhog": "woodchuck", "hog": "boar", "cattle": "cow"}
_SAME |= {"car": "vehicle", "truck": "vehicle", "atv": "vehicle"}
_IRREGULAR = {"people": "people", "children": "child", "men": "man", "women": "woman"}
_IRREGULAR |= {"mice": "mouse", "geese": "goose", "wolves": "wolf", "calves": "calf"}
# Answers that mean "there is nothing to see"...
_EMPTY = {
    "", "animal free", "blank", "empty", "false positive", "falsepositive", "false_positive",
    "no animal", "no human", "no person", "no subject", "none", "nothing",
}  # fmt: skip
# ...and "there is something, but I cannot tell what".
_UNSURE = {"animal", "mammal", "undetermined", "unclear", "unidentified", "unknown", "unsure"}
# Words that wrap an answer rather than name an animal.
_WRAPPERS = {"answer", "category", "result", "value"}


def singular(word: str) -> str:
    """The singular of an English animal name; other words stay as they are."""
    if word in _IRREGULAR:
        return _IRREGULAR[word]
    if len(word) < 4 or not word.endswith("s") or word.endswith(("ss", "us", "is", "ros")):
        return word
    if word.endswith("ies") and len(word) > 4:
        return f"{word[:-3]}y"
    if word.endswith(("ches", "shes", "xes", "sses")):
        return word[:-2]
    return word[:-1]


def split_labels(text: str | None, aliases: dict[str, str] | None = None) -> list[str]:
    """Every label named in a text such as "Mountain lion, people" or "dog-human".

    Words that say nothing was seen are left out, so an empty answer gives [].
    """
    found: set[str] = set()
    text = unicodedata.normalize("NFKC", text or "").lower()
    for part in re.split(r"[,;/&+|\n]|\band\b", text):
        # "dog-human" is two labels, but "white-tailed deer" is one name.
        for name in _join_adjectives(re.split(r"\s*-\s*(?!(?!un)\w{2,}ed\b)", part)):
            if label := _label(name, aliases or {}):
                found.add(label)
    return sorted(found)


def _join_adjectives(words: list[str]) -> list[str]:
    """Undo hyphens inside a name: ["red", "fox", "human"] -> ["red fox", "human"]."""
    names: list[str] = []
    start = ""
    for word in words:
        if word in _ADJECTIVES or re.fullmatch(r"\w+-\w{2,}ed", word):
            start += f"{word} "
        else:
            names.append(start + word)
            start = ""
    return [*names, start] if start else names


def _label(name: str, aliases: dict[str, str]) -> str:
    words = [w for w in re.split(r"[\W_]+", name) if w and w not in _WRAPPERS]
    if words:
        words[-1] = singular(words[-1])
    plain = " ".join(words)
    if plain not in aliases:
        plain = _SAME.get(plain, plain)
    if plain in aliases:  # The user's own name for it is the last word.
        plain = " ".join(re.split(r"[\W_]+", aliases[plain]))
    return "" if plain in _EMPTY or plain == FALSE_POSITIVES else plain.replace(" ", "_")


def is_unsure(label: str) -> bool:
    """Whether a label such as "unidentified_animal" does not name an animal."""
    return not _UNSURE.isdisjoint(label.split("_"))


def common_name(name: str) -> str:
    """The everyday name of a species: "Eastern gray squirrel" -> "squirrel"."""
    name = " ".join(re.split(r"[\W_]+", name.lower())).strip()
    for whole in _WHOLE_NAMES:
        if name.endswith(whole):
            return whole
    return name.rsplit(" ", 1)[-1]


def simplify(label: str) -> str:
    """Shorten "gray_squirrel" to "squirrel", but leave "mountain_lion" alone."""
    short = common_name(label)
    return short if short in GENERIC_LABELS else label


def parse_aliases(text: str | None) -> dict[str, str]:
    """Read "eastern cottontail=rabbit, possum=opossum"."""
    aliases = {}
    for pair in (text or "").split(","):
        name, equals, alias = pair.partition("=")
        words = re.split(r"[\W_]+", name.strip().lower())
        if equals and alias.strip() and any(words):
            aliases[" ".join(w for w in words if w)] = alias.strip().lower()
    return aliases


def category_folder(labels: str | Iterable[str], aliases: dict[str, str] | None = None) -> str:
    """The folder for a text or for a list of labels; no label means an empty photo."""
    if isinstance(labels, str):
        labels = split_labels(labels, aliases)
    return "-".join(sorted(set(labels))) or FALSE_POSITIVES


def labels_of(folder: str | None) -> set[str]:
    """The labels a category folder stands for."""
    return set() if folder is None or folder in NON_SIGHTING_FOLDERS else set(folder.split("-"))


def folder_name(name: str, titles: dict[str, str]) -> str | None:
    """The camera folder a user means by "Back Field", "back_field" or its title.

    `titles` maps the existing camera folders to the cameras' names.
    """
    wanted = re.sub(r"[\W_]+", " ", name).strip().lower()
    for folder, title in titles.items():
        if wanted in (re.sub(r"[\W_]+", " ", text).strip().lower() for text in (folder, title)):
            return folder
    return None


def pretty_category(folder: str) -> str:
    """Readable folder title, e.g. 'dog-human' -> 'Dog & human'."""
    special = {
        FALSE_POSITIVES: "Empty (false positives)",
        UNCERTAIN: "Needs review",
        REFERENCE: "Reference photos",
        "unknown": "Unsorted (legacy)",
    }
    if folder in special:
        return special[folder]
    words = folder.replace("_", " ").split("-")
    text = " & ".join(words) if len(words) == 2 else ", ".join(words)
    return text[:1].upper() + text[1:]
