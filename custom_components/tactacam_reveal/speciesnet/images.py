"""Load and scale photos the way SpeciesNet was trained to see them."""

from __future__ import annotations

import numpy as np
from PIL import Image, ImageFile, ImageOps


def blank() -> np.ndarray:
    """A photo of nothing, in the shape that needs the most memory."""
    return np.full((1440, 1920, 3), 114, np.uint8)


def load(source: str) -> tuple[np.ndarray, bool]:
    """An upright RGB image as a height x width x 3 array, and whether it is whole.

    A photo that was cut off while it was sent over the cell network still counts.
    Pillow fills what is missing with grey. That grey tells it from the photos of
    cameras that only leave out the end marker.
    """
    try:
        return _load(source)[0], True
    except OSError:
        ImageFile.LOAD_TRUNCATED_IMAGES = True
        try:
            image, ends_grey = _load(source)
            return image, not ends_grey
        finally:
            ImageFile.LOAD_TRUNCATED_IMAGES = False


def _load(source: str) -> tuple[np.ndarray, bool]:
    with Image.open(source) as file:
        image = file.convert("RGB")
    width, height = image.size
    corner = image.crop((max(width - 8, 0), max(height - 8, 0), width, height))
    ends_grey = all(126 <= low <= high <= 130 for low, high in corner.getextrema())
    return np.asarray(ImageOps.exif_transpose(image)), ends_grey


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
