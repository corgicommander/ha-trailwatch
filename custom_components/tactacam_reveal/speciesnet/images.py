"""Load and scale photos the way SpeciesNet was trained to see them."""

from __future__ import annotations

from typing import BinaryIO

import numpy as np
from PIL import Image, ImageFile, ImageOps

# A photo that was cut off while it was sent over the cell network still counts.
ImageFile.LOAD_TRUNCATED_IMAGES = True


def blank() -> np.ndarray:
    """A photo of nothing, as large as those of the cameras."""
    return np.full((1080, 1920, 3), 114, np.uint8)


def load(source: str | BinaryIO) -> np.ndarray:
    """An upright RGB image as a height x width x 3 array."""
    with Image.open(source) as image:
        return np.asarray(ImageOps.exif_transpose(image.convert("RGB")))


def resize(image: np.ndarray, width: int, height: int) -> np.ndarray:
    """Bilinear scaling without smoothing, as in OpenCV and torchvision.

    Pillow's own resize smooths when it shrinks, which changes the scores.
    """
    top, bottom, down = _neighbours(height, image.shape[0])
    left, right, across = _neighbours(width, image.shape[1])
    down, across = down[:, None, None], across[None, :, None]

    def blend(rows: np.ndarray) -> np.ndarray:
        rows = image[rows].astype(np.float32)
        return rows[:, left] * (1 - across) + rows[:, right] * across

    return blend(top) * (1 - down) + blend(bottom) * down


def _neighbours(new: int, old: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """For each new pixel the two old ones around it, and the second one's share."""
    place = np.clip((np.arange(new) + 0.5) * old / new - 0.5, 0, old - 1)
    first = place.astype(np.int64)
    return first, np.minimum(first + 1, old - 1), (place - first).astype(np.float32)
