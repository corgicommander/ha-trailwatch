"""The photo archive on disk: names, folders, and moving files between them.

    <media>/tactacam_reveal/<camera>/<date>_<time>_<Reveal id>_photo.jpg
    <media>/tactacam_reveal/<camera>/<category>/...

A clip has the name of its photo with _video.mp4 at the end and always lies
next to it. Functions that touch files run in the executor.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from datetime import datetime, timedelta
import filecmp
import io
from pathlib import Path
import re
from typing import NamedTuple

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .labels import (
    COMMON_LABELS,
    FALSE_POSITIVES,
    LEGACY_FOLDERS,
    NON_SIGHTING_FOLDERS,
    REFERENCE,
    UNCERTAIN,
    labels_of,
    pretty_category,
)

PHOTO = "_photo.jpg"
VIDEO = "_video.mp4"
# Stills taken from clips for the AI to look at; deleted right after.
FRAMES_FOLDER = ".frames"

# ------------------------------------------------------------------- places


def archive_location(hass: HomeAssistant) -> tuple[str, Path]:
    """The media directory's id and the archive folder in it."""
    media_dirs = hass.config.media_dirs
    if not media_dirs:
        return "local", Path(hass.config.path("media")) / DOMAIN
    source_id = "local" if "local" in media_dirs else next(iter(media_dirs))
    return source_id, Path(media_dirs[source_id]) / DOMAIN


def media_id_for(hass: HomeAssistant, relative: str) -> str:
    """Media-source ID of an archived file."""
    source_id, _ = archive_location(hass)
    return f"media-source://media_source/{source_id}/{DOMAIN}/{relative}"


def media_url_path(hass: HomeAssistant, relative: str) -> str:
    """Path under Home Assistant's /media endpoint, before signing."""
    source_id, _ = archive_location(hass)
    return f"/media/{source_id}/{DOMAIN}/{relative}"


def relative_from_media_id(hass: HomeAssistant, media_content_id: str) -> str | None:
    """Return the archive-relative path for either media-source ID form."""
    source_id, _ = archive_location(hass)
    for prefix in (
        f"media-source://media_source/{source_id}/{DOMAIN}/",
        f"media-source://{DOMAIN}/",
    ):
        if media_content_id.startswith(prefix):
            return media_content_id[len(prefix) :]
    return None


# -------------------------------------------------------------------- names


def safe_name(value: str, fallback: str = "reveal_camera") -> str:
    """A name as a file or folder name."""
    return re.sub(r"[^a-zA-Z0-9._-]+", "_", value.strip()).strip("._") or fallback


def photo_of(relative: str) -> str:
    """The photo that belongs to a clip (or the photo itself)."""
    return relative.removesuffix(VIDEO) + PHOTO if relative.endswith(VIDEO) else relative


def video_of(relative: str) -> str:
    """The clip that belongs to a photo (or the clip itself)."""
    return relative.removesuffix(PHOTO) + VIDEO if relative.endswith(PHOTO) else relative


def camera_of(relative: str) -> str:
    """Camera folder of an archived file."""
    return relative.split("/", 1)[0]


def folder_of(relative: str) -> str | None:
    """Category folder of an archived file, or None when it is unsorted."""
    parts = relative.split("/")
    return parts[1] if len(parts) > 2 else None


def reveal_time(value: str | None) -> datetime | None:
    """Parse Reveal's MMDDYYYYHHMMSS (camera local time, kept naive)."""
    try:
        return datetime.strptime(value or "", "%m%d%Y%H%M%S")
    except ValueError:
        return None


def capture_time(name: str) -> datetime | None:
    """When a photo was taken, from its file name (camera local time, naive)."""
    if match := re.search(r"-(\d{14})-", name):
        return reveal_time(match.group(1))
    if match := re.match(r"(\d{4}-\d{2}-\d{2})[_T ](\d{2})-(\d{2})-(\d{2})", name):
        try:
            return datetime.fromisoformat(f"{match[1]}T{match[2]}:{match[3]}:{match[4]}")
        except ValueError:
            return None
    return None


def capture_date(name: str) -> str | None:
    """Return YYYY-MM-DD from a Reveal file name, or None when it has no date."""
    if taken := capture_time(name):
        return taken.date().isoformat()
    match = re.match(r"(\d{4}-\d{2}-\d{2})_", name)
    return match.group(1) if match else None


def with_zone(taken: datetime | None) -> str | None:
    """A camera's local time as ISO 8601 with a time zone, for events."""
    return dt_util.as_local(taken).isoformat() if taken else None


def captured_text(name: str | None) -> str | None:
    """Capture time as shown to people."""
    taken = capture_time(name or "")
    return taken.strftime("%Y-%m-%d %H:%M") if taken else None


def friendly_name(camera: str, name: str, folder: str | None) -> str:
    """A download's name for people: "Back Field 2026-12-26 18-07-15 Deer"."""
    taken = capture_time(name)
    parts = [camera, f"{taken:%Y-%m-%d %H-%M-%S}" if taken else ""]
    if labels_of(folder):
        parts.append(pretty_category(folder))
    text = " ".join(filter(None, parts))
    return "".join(c for c in text if c.isalnum() or c in " .-_&,()'")


def sort_key(name: str) -> str:
    """Sorts file names by capture time."""
    taken = capture_time(name)
    return taken.isoformat() if taken else name


def clip_number(name: str) -> str:
    """Trailing digits of a Reveal file name, e.g. SYFW02411 -> 02411."""
    match = re.search(r"(\d+)(?:\.\w+)?$", name.removesuffix(PHOTO).removesuffix(VIDEO))
    return match.group(1)[-5:] if match else ""


# -------------------------------------------------------------------- files


def write_atomic(path: Path, content: bytes) -> None:
    """Write a file so that nobody ever sees half of it."""
    path.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.part")
    temporary.write_bytes(content)
    temporary.replace(path)


def locate_media(root: Path, relative: str) -> Path | None:
    """Find an archived file, following it if it was sorted into a subfolder.

    Returns None when the path escapes the archive or no file matches.
    """
    base = root.resolve()
    try:
        candidate = (base / relative).resolve()
        parts = candidate.relative_to(base).parts
    except ValueError:
        return None
    if candidate.is_file():
        return candidate
    if len(parts) < 2 or not re.fullmatch(r"[\w.-]+", parts[-1]):
        return None
    camera_dir = base / parts[0]
    if not camera_dir.is_dir():
        return None
    return next((p for p in camera_dir.rglob(parts[-1]) if p.is_file()), None)


def locate_relative(root: Path, relative: str) -> str | None:
    """Like locate_media, but archive-relative."""
    found = locate_media(root, relative)
    return found.relative_to(root.resolve()).as_posix() if found else None


def move_to_category(root: Path, relative: str, folder: str, *, follow: bool = True) -> str:
    """Move a photo and its clip into <camera>/<folder>/; return the new path.

    Raises FileNotFoundError when the photo is missing or, with follow=False,
    when somebody moved it in the meantime.
    """
    base = root.resolve()
    source = locate_media(base, relative)
    if source is None or (not follow and source != base / relative):
        raise FileNotFoundError(relative)
    camera_dir = base / source.relative_to(base).parts[0]
    target_dir = camera_dir / folder
    target_dir.mkdir(parents=True, exist_ok=True)
    old_dir = source.parent
    for sibling in {source, source.with_name(video_of(source.name))}:
        if sibling.is_file() and sibling.parent != target_dir:
            sibling.replace(target_dir / sibling.name)
    # Drop category folders that the move left empty.
    if old_dir not in (camera_dir, target_dir) and not any(old_dir.iterdir()):
        old_dir.rmdir()
    return (target_dir / source.name).relative_to(base).as_posix()


def remove_leftovers(root: Path) -> None:
    """Delete temporary files that an interrupted run left behind."""
    for camera_dir in camera_folders(root):
        for path in (*camera_dir.glob("*.part"), *camera_dir.glob(f"{FRAMES_FOLDER}/*")):
            path.unlink(missing_ok=True)


# ------------------------------------------------------------------ listings


def camera_folders(root: Path) -> Iterator[Path]:
    """The folder of every camera."""
    base = root.resolve()
    if base.is_dir():
        for path in base.iterdir():
            if path.is_dir() and not path.name.startswith((".", "@")):
                yield path


def find_photos(
    root: Path,
    cameras: Iterable[str] | None,
    since: str | None,
    until: str | None,
) -> list[str]:
    """List archive-relative photos by the time they were taken, without
    reference photos."""
    base = root.resolve()
    wanted = None if cameras is None else set(cameras)
    found = []
    for camera_dir in camera_folders(root):
        if wanted is not None and camera_dir.name not in wanted:
            continue
        for photo in camera_dir.rglob(f"*{PHOTO}"):
            relative = photo.relative_to(base)
            folders = relative.parts[1:-1]
            if REFERENCE in folders or any(p.startswith((".", "@")) for p in folders):
                continue
            date = capture_date(photo.name)
            if (since and (not date or date < since)) or (until and (not date or date > until)):
                continue
            found.append((sort_key(photo.name), relative.as_posix()))
    return [relative for _, relative in sorted(found)]


def camera_reference(root: Path, camera_folder: str) -> tuple[list[str], str]:
    """The two newest reference photos and the notes in <camera>/reference/."""
    base = root.resolve()
    ref_dir = base / camera_folder / REFERENCE
    if not ref_dir.is_dir():
        return [], ""
    photos = [p for p in ref_dir.iterdir() if p.suffix.lower() in (".jpg", ".jpeg", ".png")]
    # Scenes change with the seasons: the last ones added count.
    photos.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    notes_file = ref_dir / "scene.txt"
    notes = notes_file.read_text(encoding="utf-8").strip() if notes_file.is_file() else ""
    return [p.relative_to(base).as_posix() for p in photos[:2]], notes


class ReviewList(NamedTuple):
    """What the review screen needs to know about the archive."""

    photos: list[str]  # Waiting for a person, newest first.
    videos: set[str]  # Those of them that have a clip.
    labels: list[str]
    cameras: list[str]


def list_review(root: Path, skip: set[str]) -> ReviewList:
    """Look through all camera folders except those in `skip`."""
    base = root.resolve()
    photos: list[str] = []
    videos: set[str] = set()
    labels = set(COMMON_LABELS)
    cameras = [camera_dir for camera_dir in camera_folders(root) if camera_dir.name not in skip]
    for camera_dir in cameras:
        for folder in camera_dir.iterdir():
            if folder.name == UNCERTAIN and folder.is_dir():
                for path in folder.iterdir():
                    relative = path.relative_to(base).as_posix()
                    if path.name.endswith(PHOTO):
                        photos.append(relative)
                    elif path.name.endswith(VIDEO):
                        videos.add(photo_of(relative))
            elif (
                folder.name not in NON_SIGHTING_FOLDERS
                and not folder.name.startswith((".", "@"))
                and folder.is_dir()
            ):
                labels.update(folder.name.split("-"))
    photos.sort(key=lambda relative: sort_key(relative.rsplit("/", 1)[-1]), reverse=True)
    return ReviewList(photos, videos, sorted(labels), sorted(c.name for c in cameras))


def all_sightings(root: Path, limit: int) -> list[str]:
    """Newest sorted sightings across all cameras."""
    base = root.resolve()
    found = []
    for camera_dir in camera_folders(root):
        for photo in camera_dir.glob(f"*/*{PHOTO}"):
            folder = photo.parent.name
            if folder not in NON_SIGHTING_FOLDERS and not folder.startswith((".", "@")):
                found.append((sort_key(photo.name), photo.relative_to(base).as_posix()))
    found.sort(reverse=True)
    return [relative for _, relative in found[:limit]]


def delete_old_false_positives(root: Path, days: int, today: str, skip: set[str]) -> int:
    """Delete empty photos (and clips) captured more than `days` ago, except
    those of the cameras in `skip`.

    `today` is YYYY-MM-DD. Returns how many photos went.
    """
    cutoff = (datetime.fromisoformat(today) - timedelta(days=days)).date().isoformat()
    removed = 0
    for camera_dir in camera_folders(root):
        if camera_dir.name in skip:
            continue
        for photo in camera_dir.glob(f"{FALSE_POSITIVES}/*{PHOTO}"):
            captured = capture_date(photo.name)
            if captured is not None and captured < cutoff:
                photo.unlink(missing_ok=True)
                photo.with_name(video_of(photo.name)).unlink(missing_ok=True)
                removed += 1
    return removed


# ------------------------------------------------------------------ gallery

# What to show besides a single label.
SIGHTINGS = "sightings"
UNSORTED = "unsorted"
EVERYTHING = "everything"


class Item(NamedTuple):
    """A photo, a clip, or both; sorts by the time it was taken."""

    taken: str
    camera: str
    stem: str
    folder: str | None
    has_photo: bool
    has_clip: bool

    @property
    def name(self) -> str:
        """The file it is known by."""
        return self.stem + (PHOTO if self.has_photo else VIDEO)

    @property
    def path(self) -> str:
        """Archive-relative path of that file."""
        return "/".join(filter(None, (self.camera, self.folder, self.name)))

    def is_in(self, what: str) -> bool:
        """Whether it belongs to a label or one of the groups above."""
        if what == EVERYTHING:
            return True
        if what == SIGHTINGS:
            return bool(labels_of(self.folder))
        if what == UNSORTED:
            return self.folder is None or self.folder in LEGACY_FOLDERS
        return what == self.folder or what in labels_of(self.folder)


def scan(root: Path) -> list[Item]:
    """Everything in the archive except reference photos, newest first."""
    items = []
    for camera in camera_folders(root):
        for folder in (camera, *(p for p in camera.iterdir() if p.is_dir())):
            if folder.name == REFERENCE or folder.name.startswith((".", "@")):
                continue
            names = {path.name for path in folder.iterdir()}
            photos = {name.removesuffix(PHOTO) for name in names if name.endswith(PHOTO)}
            clips = {name.removesuffix(VIDEO) for name in names if name.endswith(VIDEO)}
            for stem in photos | clips:
                taken = capture_time(stem)
                items.append(
                    Item(
                        taken.isoformat() if taken else "",
                        camera.name,
                        stem,
                        None if folder == camera else folder.name,
                        stem in photos,
                        stem in clips,
                    )
                )
    items.sort(reverse=True)
    return items


def shrink(picture: Path | bytes, target: Path, size: int) -> bytes:
    """A smaller JPEG of a picture, also written to `target`."""
    from PIL import Image, ImageOps

    with Image.open(io.BytesIO(picture) if isinstance(picture, bytes) else picture) as image:
        # Lets the decoder skip what is thrown away anyway.
        image.draft("RGB", (size, size))
        image = ImageOps.exif_transpose(image).convert("RGB")
        image.thumbnail((size, size))
        out = io.BytesIO()
        image.save(out, "JPEG", quality=78, progressive=True)
    write_atomic(target, out.getvalue())
    return out.getvalue()


def clean_thumbnails(folder: Path, root: Path) -> None:
    """Delete the small pictures of photos that are gone."""
    kept = {f"{item.camera}/{item.name}.jpg" for item in scan(root)}
    for path in folder.glob("*/*"):
        if path.relative_to(folder).as_posix() not in kept:
            path.unlink(missing_ok=True)


def thumbnail_folder(hass: HomeAssistant) -> Path:
    """Where small pictures are kept: they can be made again at any time."""
    return Path(hass.config.cache_path(DOMAIN, "thumbnails"))


# -------------------------------------------------------------------- clips


def find_still(
    root: Path, camera_folder: str, video_id: str, uploaded: datetime | None
) -> tuple[str | None, bool]:
    """The archived photo that a clip belongs to, and whether that already has a clip.

    Reveal stamps a clip with its upload time, so the clip number ties it to
    its still (file names with "-V-"): the newest one with that number taken
    before the upload, as numbers start again with a new card. Only a clip
    without a number goes by time, to the nearest still within five minutes.
    """
    base = root.resolve()
    camera_dir = base / camera_folder
    if not camera_dir.is_dir():
        return None, False
    # Without a photo, a clip is stored under its own id.
    if any(camera_dir.rglob(f"*_{safe_name(video_id)}{VIDEO}")):
        return None, True
    number = clip_number(video_id)
    best: tuple[datetime | timedelta, Path] | None = None
    for photo in camera_dir.rglob(f"*-V-*{PHOTO}"):
        taken = capture_time(photo.name)
        if taken is None:
            continue
        if number:
            # A day of tolerance: the two times may be from different time zones.
            in_time = uploaded is None or taken <= uploaded + timedelta(days=1)
            if clip_number(photo.name) == number and in_time and (not best or taken > best[0]):
                best = taken, photo
        elif uploaded and not photo.with_name(video_of(photo.name)).exists():
            gap = abs(uploaded - taken)
            if gap <= timedelta(minutes=5) and (not best or gap < best[0]):
                best = gap, photo
    if not best:
        return None, False
    photo = best[1]
    return photo.relative_to(base).as_posix(), photo.with_name(video_of(photo.name)).exists()


def find_copies(root: Path, cameras: Iterable[str]) -> list[Path]:
    """Clips stored under their own id although their photo has the same clip.

    Releases before 1.1 could do that. A copy whose folder says more than that of
    the photo is not among them, so that no label gets lost.
    """
    base = root.resolve()
    copies = []
    for camera in cameras:
        paired: dict[tuple[str, int], list[Path]] = {}
        alone: dict[tuple[str, int], list[Path]] = {}
        for clip in (base / camera).rglob(f"*{VIDEO}"):
            group = paired if "-V-" in clip.name else alone  # As in find_still.
            key = clip_number(clip.name), clip.stat().st_size
            if key[0]:
                group.setdefault(key, []).append(clip)
        for key, clips in alone.items():
            for clip in clips:
                labels = labels_of(folder_of(clip.relative_to(base).as_posix()))
                for original in paired.get(key, ()):
                    known = labels_of(folder_of(original.relative_to(base).as_posix()))
                    if labels <= known and filecmp.cmp(clip, original, shallow=False):
                        copies.append(clip)
                        break
    return copies


def remove_copies(root: Path, cameras: Iterable[str]) -> int:
    """Delete those copies and the stills that were taken from them."""
    copies = find_copies(root, cameras)
    for clip in copies:
        clip.unlink()
        clip.with_name(photo_of(clip.name)).unlink(missing_ok=True)
        folder = clip.parent
        if folder.parent.parent == root.resolve() and not any(folder.iterdir()):
            folder.rmdir()
    return len(copies)


def reunite_clips(root: Path, cameras: Iterable[str]) -> list[str]:
    """Put clips that lie unsorted in a camera folder next to their sorted photo.

    Returns those clips and the ones that have no photo at all, oldest first.
    """
    base = root.resolve()
    found = []
    for camera in cameras:
        for clip in sorted((base / camera).glob(f"*{VIDEO}")):
            photo = locate_media(base, f"{camera}/{photo_of(clip.name)}")
            if photo and photo.parent == clip.parent:
                continue  # Both are unsorted and will be sorted together.
            if photo:
                clip = clip.replace(photo.with_name(clip.name))
            found.append(clip.relative_to(base).as_posix())
    return found
