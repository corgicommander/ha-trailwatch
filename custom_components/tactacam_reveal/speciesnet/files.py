"""The official model files, and what they are turned into."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import NamedTuple


class Download(NamedTuple):
    """A file to fetch, and about how large it is."""

    url: str
    name: str
    size: int


DETECTOR = Download(
    "https://github.com/agentmorris/MegaDetector/releases/download/v5.0/md_v5a.0.1.pt",
    "md_v5a.0.1.pt",
    280_767_041,
)
# Its page is https://www.kaggle.com/models/google/speciesnet; no account is needed.
CLASSIFIER = Download(
    "https://www.kaggle.com/api/v1/models/google/speciesnet/pyTorch/v4.0.3a/1/download",
    "speciesnet-v4.0.3a.tar.gz",
    209_008_825,
)
DOWNLOADS = (DETECTOR, CLASSIFIER)

# Disk space while setting up (at most 1.12 GB, and a reserve for everything else
# on this disk), and what is kept.
WORK_BYTES = 1_400_000_000
KEEP_BYTES = 400_000_000

DETECTOR_BIN = "detector.bin"
CLASSIFIER_BIN = "classifier.bin"
LABELS = "labels.txt"
TAXONOMY = "taxonomy.txt"
GEOFENCE = "geofence.json"
MODEL_FILES = (DETECTOR_BIN, CLASSIFIER_BIN, LABELS, TAXONOMY, GEOFENCE)
# Written last, when everything else is in place, with the checksums of all that.
READY = "ready-1"


def is_ready(folder: Path) -> bool:
    """Whether the converted models are in place."""
    return all((folder / name).is_file() for name in (*MODEL_FILES, READY))


def checksum(path: Path) -> str:
    """The SHA-256 of a file."""
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def discard_damaged(folder: Path) -> bool:
    """Have the models made again if a file is not what it was. Returns whether so."""
    ready = folder / READY
    if not ready.is_file():
        return False
    try:
        checksums = json.loads(ready.read_text(encoding="utf-8"))
        if all(checksum(folder / name) == checksums[name] for name in MODEL_FILES):
            return False
    except (OSError, ValueError, KeyError, TypeError):
        pass  # The list itself is damaged, or a file is missing.
    ready.unlink()
    return True
