"""Run both networks on a photo or clip and describe what was found.

The answers have the same shape as those of the stand-alone camera-trap
classifier server, so Trailwatch treats both alike.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
import tempfile
from typing import Any

import numpy as np

from . import images
from .clips import stills
from .detector import Detection, detect
from .ensemble import Answer, Ensemble
from .files import CLASSIFIER_BIN, DETECTOR_BIN, GEOFENCE, LABELS, TAXONOMY

MODEL_VERSION = "4.0.3a"

# SpeciesNet names what is in every box the detector is at least this sure of...
_MIN_CONFIDENCE = 0.1
# ...but each box takes time, and a herd needs only a few of them.
_MAX_SUBJECTS = 5
_CROP_SIZE = 480

# Which frame speaks for a clip: anything alive beats an empty frame.
_RANK = {"animal": 4, "human": 3, "vehicle": 2, "unknown": 1, "blank": 0}


class Net:
    """One ncnn network."""

    def __init__(self, param: Path, weights: Path, threads: int, *, small: bool) -> None:
        import ncnn

        self._ncnn = ncnn
        self._net = ncnn.Net()
        options = self._net.opt
        options.num_threads = threads
        options.lightmode = True
        # These cost several hundred MB and save only a fraction of a second.
        options.use_winograd43_convolution = False
        options.use_winograd63_convolution = False
        if small:
            options.use_winograd_convolution = False
            options.use_sgemm_convolution = False
        if self._net.load_param(str(param)) or self._net.load_model(str(weights)):
            raise RuntimeError(f"Unable to load {weights.name}")

    def run(self, values: np.ndarray, outputs: list[str]) -> list[np.ndarray]:
        # `values` must stay referenced: an ncnn Mat does not own its numpy data.
        values = np.ascontiguousarray(values, np.float32)
        extractor = self._net.create_extractor()
        extractor.input("in0", self._ncnn.Mat(values))
        results = []
        for name in outputs:
            code, mat = extractor.extract(name)
            if code:
                raise MemoryError(f"ncnn stopped with code {code}")
            results.append(np.array(mat))
        return results


class Engine:
    """SpeciesNet, loaded and ready."""

    def __init__(self, models: Path, threads: int, *, small: bool = False) -> None:
        graphs = Path(__file__).parent
        self._detector, self._classifier = (
            Net((graphs / name).with_suffix(".param"), models / name, threads, small=small)
            for name in (DETECTOR_BIN, CLASSIFIER_BIN)
        )
        labels = (models / LABELS).read_text(encoding="utf-8").splitlines()
        taxonomy = (models / TAXONOMY).read_text(encoding="utf-8").splitlines()
        geofence = json.loads((models / GEOFENCE).read_text(encoding="utf-8"))
        self._ensemble = Ensemble(
            [label.strip() for label in labels], [t.strip() for t in taxonomy], geofence
        )

    def photo(
        self, image: np.ndarray, country: str | None = None, region: str | None = None
    ) -> dict[str, Any]:
        """Describe an RGB image."""
        detections = detect(self._detector, image)
        boxes = [d for d in detections if d.confidence >= _MIN_CONFIDENCE][:_MAX_SUBJECTS]
        subjects = []
        top: list[dict[str, Any]] = []
        for box in boxes or detections[:1] or [None]:
            kind, confidence = (box.kind, box.confidence) if box else ("animal", 0.0)
            scores = self._classify(image, box)
            answer = self._ensemble.decide(kind, confidence, scores, country, region)
            subjects.append({**_describe(answer), "confidence": confidence})
            top = top or [
                {"common_name": _common_name(self._ensemble.labels[i]), "score": float(scores[i])}
                for i in np.argsort(-scores)[:5]
            ]
        first = {key: value for key, value in subjects[0].items() if key != "confidence"}
        height, width = image.shape[:2]
        return {
            **first,
            "subjects": subjects,
            "detections": [
                {
                    "label": d.kind,
                    "confidence": d.confidence,
                    "bbox": [
                        d.left / width,
                        d.top / height,
                        (d.right - d.left) / width,
                        (d.bottom - d.top) / height,
                    ],
                }
                for d in detections
            ],
            "top_classifications": top,
            "model_version": MODEL_VERSION,
        }

    def clip(
        self,
        path: str,
        ffmpeg: str,
        count: int,
        country: str | None = None,
        region: str | None = None,
    ) -> dict[str, Any]:
        """Describe a clip by its most telling still."""
        with tempfile.TemporaryDirectory(prefix="trailwatch-") as folder:
            files = stills(ffmpeg, path, Path(folder), count)
            frames = [
                {"time": seconds, **self.photo(images.load(str(file))[0], country, region)}
                for file, seconds in files
            ]
            best = max(range(len(frames)), key=lambda i: telling(frames[i]))
            picture = files[best][0].read_bytes()
        return {
            **frames[best],
            "frame_index": best,
            "frames": frames,
            "frame_jpeg": base64.b64encode(picture).decode(),
        }

    def _classify(self, image: np.ndarray, box: Detection | None) -> np.ndarray:
        """The probability of every label for what is in the box (or the whole image)."""
        if box:
            crop = image[box.top : box.bottom, box.left : box.right]
            image = crop if crop.size else image
        # Whole 8-bit steps, as SpeciesNet does it, then from -1 to 1.
        pixels = np.floor(images.resize(image, _CROP_SIZE, _CROP_SIZE) / 255 * 255.999)
        logits = self._classifier.run(pixels.transpose(2, 0, 1) / 128 - 1, ["out0"])[0]
        logits = logits.reshape(-1).astype(np.float64)
        odds = np.exp(logits - logits.max())
        return odds / odds.sum()


def telling(result: dict[str, Any]) -> tuple[int, int, float]:
    """Sort key: how much a still says about its clip."""
    score = result["score"] or 0
    # A precise name only counts when the model was fairly sure of it.
    precision = 0
    if score >= 0.6:
        precision = sum(1 for value in result["taxonomy"].values() if value)
    return _RANK.get(result["kind"], 0), precision, score


def _common_name(label: str) -> str:
    return label.rsplit(";", 1)[-1]


def _describe(answer: Answer) -> dict[str, Any]:
    """An answer the way the classifier server words it."""
    _, *ranks, common = (answer.label.split(";") + [""] * 7)[:7]
    if common == "no cv result":  # SpeciesNet's marker for "could not tell".
        ranks, common = [""] * 5, "unknown"
    return {
        "kind": common if common in ("blank", "human", "vehicle", "unknown") else "animal",
        "common_name": common,
        "score": answer.score,
        "source": answer.source,
        "taxonomy": dict(zip(("class", "order", "family", "genus", "species"), ranks, strict=True)),
    }
