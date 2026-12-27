"""Turn the downloaded files into those that the engine reads."""

from __future__ import annotations

from collections.abc import Callable
import gzip
import json
import os
from pathlib import Path
import shutil
import tarfile
from typing import Any, BinaryIO

from .files import (
    CLASSIFIER,
    CLASSIFIER_BIN,
    DETECTOR,
    DETECTOR_BIN,
    DOWNLOADS,
    GEOFENCE,
    LABELS,
    MODEL_FILES,
    READY,
    TAXONOMY,
    checksum,
)
from .weights import convert_classifier, convert_detector

# The converted weights that were compared with the original models.
_SHA256 = {
    DETECTOR_BIN: "9d8aecb0cde2d388417113e3eae34d66d4781774b4ef42b8e4c42b673d080486",
    CLASSIFIER_BIN: "8d22eff090869c93d322b2a7f66c6750025ef1ff56d51bc846f7dfa22af43cb4",
}
_CHECKPOINT = "classifier.pt"


def prepare(folder: Path) -> None:
    """Convert the downloads and delete them."""
    download = DETECTOR
    try:
        _write(folder / DETECTOR_BIN, convert_detector, folder / DETECTOR.name)
        download = CLASSIFIER
        _extract(folder / CLASSIFIER.name, folder)
        _write(folder / CLASSIFIER_BIN, convert_classifier, folder / _CHECKPOINT)
        _check_labels(folder)
    except Exception as err:
        # All of this can be made again, and no disk may stay full because of it.
        for name in (*MODEL_FILES, _CHECKPOINT):
            (folder / name).unlink(missing_ok=True)
        # A full disk is not its fault. Anything else is, and it is fetched again.
        if isinstance(err, gzip.BadGzipFile) or not isinstance(err, (MemoryError, OSError)):
            (folder / download.name).unlink(missing_ok=True)
        raise
    checksums = {name: checksum(folder / name) for name in MODEL_FILES}
    (folder / READY).write_text(json.dumps(checksums), encoding="utf-8")
    for name in (*(download.name for download in DOWNLOADS), _CHECKPOINT):
        (folder / name).unlink(missing_ok=True)


def _write(target: Path, convert: Callable[[str, str, BinaryIO], None], checkpoint: Path) -> None:
    """Convert one checkpoint, unless that was done before."""
    if target.is_file() and checksum(target) == _SHA256[target.name]:
        return
    graph = (Path(__file__).parent / target.name).with_suffix(".param")
    with target.open("wb") as out:
        convert(str(checkpoint), graph.read_text(encoding="utf-8"), out)
        os.fsync(out)  # A power cut must not leave a marker without the file.
    if checksum(target) != _SHA256[target.name]:
        target.unlink()
        raise ValueError(f"{checkpoint.name} is damaged or not the version that was tested")


def _extract(archive: Path, folder: Path) -> None:
    """Take what is needed out of SpeciesNet's archive."""
    with tarfile.open(archive) as files:
        members = {member.name.removeprefix("./"): member for member in files if member.isfile()}
        info: dict[str, Any] = json.load(files.extractfile(members["info.json"]))
        for key, name in (
            ("classifier", _CHECKPOINT),
            ("classifier_labels", LABELS),
            ("taxonomy", TAXONOMY),
            ("geofence", GEOFENCE),
        ):
            source = files.extractfile(members[info[key]])
            with source, (folder / name).open("wb") as out:
                shutil.copyfileobj(source, out, 1024 * 1024)
                os.fsync(out)


def _check_labels(folder: Path) -> None:
    """The names may be updated, but their number belongs to the network."""
    outputs = (Path(__file__).parent / "classifier.param").read_text(encoding="utf-8").splitlines()
    number = next(part for part in outputs[-1].split() if part.startswith("0="))
    with (folder / LABELS).open(encoding="utf-8") as labels:
        if (found := sum(1 for _ in labels)) != int(number.removeprefix("0=")):
            raise ValueError(f"{found} labels do not fit the species model")
    json.loads((folder / GEOFENCE).read_text(encoding="utf-8"))
