"""Take evenly spaced stills from a clip with ffmpeg."""

from __future__ import annotations

from pathlib import Path
import subprocess

# Stills per second to choose from, and the longest clip that is read (in stills).
_RATE = 2
_LIMIT = 240


def stills(ffmpeg: str, clip: str, folder: Path, count: int) -> list[tuple[Path, float]]:
    """Up to `count` JPEG stills and their time in seconds."""
    command = [ffmpeg, "-nostdin", "-loglevel", "error", "-i", clip, "-an"]
    command += ["-vf", f"fps={_RATE}", "-frames:v", str(_LIMIT), "-q:v", "2"]
    done = subprocess.run(
        [*command, str(folder / "%04d.jpg")], capture_output=True, timeout=120, check=False
    )
    found = sorted(folder.glob("*.jpg"))
    if not found:  # A damaged clip can still give some stills; none is a failure.
        reason = done.stderr.decode(errors="replace").strip()[-300:]
        raise ValueError(f"ffmpeg found no picture in the clip: {reason or done.returncode}")
    count = min(count, len(found))
    # From the middle of each part: the first and last frames are often dark or blurred.
    picks = [int(len(found) * (i + 0.5) / count) for i in range(count)]
    return [(found[i], i / _RATE) for i in picks]
