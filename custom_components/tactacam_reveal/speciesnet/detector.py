"""MegaDetector v5a on ncnn: where are animals, people and vehicles?"""

from __future__ import annotations

from typing import Any, NamedTuple

import numpy as np

from .images import resize

KINDS = ("animal", "human", "vehicle")

_SIZE = 1280
_STRIDES = (8, 16, 32, 64)
# Width and height of the three reference boxes at each stride, in pixels.
_ANCHORS = np.array(
    [
        [(19, 27), (44, 40), (38, 94)],
        [(96, 68), (86, 152), (180, 137)],
        [(140, 301), (303, 264), (238, 542)],
        [(436, 615), (739, 380), (925, 792)],
    ],
    np.float32,
)
_MIN_CONFIDENCE = 0.01
_MAX_OVERLAP = 0.45


class Detection(NamedTuple):
    """One box, in whole pixels of the original image."""

    kind: str
    confidence: float
    left: int
    top: int
    right: int
    bottom: int


def detect(net: Any, image: np.ndarray) -> list[Detection]:
    """Everything MegaDetector sees in an RGB image, most certain first."""
    height, width = image.shape[:2]
    canvas, scale = _letterbox(image)
    maps = net.run(canvas.transpose(2, 0, 1) / 255, [f"out{i}" for i in range(len(_STRIDES))])
    boxes, confidence, kind = _decode(maps)
    keep = _suppress_overlaps(boxes, confidence, kind)
    left, top = (canvas.shape[1] - width * scale) / 2, (canvas.shape[0] - height * scale) / 2
    boxes = (boxes[keep] - (left, top, left, top)) / scale
    boxes = np.clip(boxes, 0, (width, height, width, height)).round().astype(int)
    return [
        Detection(KINDS[k], float(c), *map(int, box))
        for box, c, k in zip(boxes, confidence[keep], kind[keep], strict=True)
    ]


def _letterbox(image: np.ndarray) -> tuple[np.ndarray, float]:
    """Scale the longest side to 1280 and pad with grey to a multiple of 64."""
    height, width = image.shape[:2]
    scale = _SIZE / max(height, width)
    new_width, new_height = round(width * scale), round(height * scale)
    if (new_width, new_height) != (width, height):
        image = np.floor(resize(image, new_width, new_height) + 0.5)
    pad_x, pad_y = -new_width % _STRIDES[-1], -new_height % _STRIDES[-1]
    left, top = pad_x // 2, pad_y // 2
    canvas = np.full((new_height + pad_y, new_width + pad_x, 3), 114, np.float32)
    canvas[top : top + new_height, left : left + new_width] = image
    return canvas, scale


def _decode(maps: list[np.ndarray]) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Boxes (left, top, right, bottom), confidences and kinds from the raw output."""
    boxes, confidences, kinds = [], [], []
    for raw, stride, anchors in zip(maps, _STRIDES, _ANCHORS, strict=True):
        # Three boxes per cell, each: x, y, width, height, objectness, one per kind.
        cells = raw.reshape(3, 5 + len(KINDS), *raw.shape[1:])
        anchor, y, x = np.nonzero(_sigmoid(cells[:, 4]) > _MIN_CONFIDENCE)
        values = _sigmoid(cells[anchor, :, y, x])
        center = (values[:, :2] * 2 - 0.5 + np.column_stack((x, y))) * stride
        half = (values[:, 2:4] * 2) ** 2 * anchors[anchor] / 2
        boxes.append(np.hstack((center - half, center + half)))
        confidences.append(values[:, 4] * values[:, 5:].max(axis=1, initial=0))
        kinds.append(values[:, 5:].argmax(axis=1))
    box, confidence, kind = map(np.concatenate, (boxes, confidences, kinds))
    sure = confidence > _MIN_CONFIDENCE
    return box[sure], confidence[sure], kind[sure]


def _suppress_overlaps(boxes: np.ndarray, confidence: np.ndarray, kind: np.ndarray) -> list[int]:
    """Indexes of the best box of every group of overlapping boxes of one kind."""
    area = np.prod(boxes[:, 2:] - boxes[:, :2], axis=1)
    order = np.argsort(-confidence, kind="stable")
    keep: list[int] = []
    while order.size:
        best, rest = order[0], order[1:]
        keep.append(int(best))
        size = np.minimum(boxes[best, 2:], boxes[rest, 2:]) - np.maximum(
            boxes[best, :2], boxes[rest, :2]
        )
        shared = np.prod(np.maximum(size, 0), axis=1)
        overlap = shared / (area[best] + area[rest] - shared)
        order = rest[(overlap <= _MAX_OVERLAP) | (kind[rest] != kind[best])]
    return keep


def _sigmoid(values: np.ndarray) -> np.ndarray:
    return 1 / (1 + np.exp(np.minimum(-values, 80)))
