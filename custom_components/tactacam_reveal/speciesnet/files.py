"""The official model files, and what they are turned into."""

from __future__ import annotations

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

# Disk space while setting up, and what is kept.
WORK_BYTES = 1_100_000_000
KEEP_BYTES = 400_000_000

DETECTOR_BIN = "detector.bin"
CLASSIFIER_BIN = "classifier.bin"
LABELS = "labels.txt"
TAXONOMY = "taxonomy.txt"
GEOFENCE = "geofence.json"
# Written last, when everything else is in place.
READY = "ready-1"


def is_ready(folder: Path) -> bool:
    """Whether the converted models are in place."""
    names = (DETECTOR_BIN, CLASSIFIER_BIN, LABELS, TAXONOMY, GEOFENCE, READY)
    return all((folder / name).is_file() for name in names)
