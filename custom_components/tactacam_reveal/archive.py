"""The photo archive on disk: names, folders, and moving files between them.

    <media>/tactacam_reveal/<camera>/<date>_<time>_<Reveal id>_photo.jpg
    <media>/tactacam_reveal/<camera>/<category>/...

A clip has the name of its photo with _video.mp4 at the end and always lies
next to it. Functions that touch files run in the executor.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from datetime import datetime, timedelta
import filecmp
from functools import wraps
import io
from pathlib import Path
import re
import threading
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
    category_folder,
    labels_of,
    pretty_category,
)

PHOTO = "_photo.jpg"
VIDEO = "_video.mp4"
# A clip that Reveal lists this long after a photo with its number may be from
# another card: the numbers start again with a new one.
SAME_CLIP = timedelta(days=30)
# Stills taken from clips for the AI to look at; deleted right after.
FRAMES_FOLDER = ".frames"

_moving = threading.RLock()


def exclusive[**P, R](function: Callable[P, R]) -> Callable[P, R]:
    """For functions that look for a file and then move it: one at a time."""

    @wraps(function)
    def run(*args: P.args, **kwargs: P.kwargs) -> R:
        with _moving:
            return function(*args, **kwargs)

    return run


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


def locate_shown(root: Path, camera: str, file: str) -> str | None:
    """The copy of a photo that the gallery shows, archive-relative.

    A photo can be there twice. The one that was sorted has the label and the clip.
    """
    found = locate_media(root, f"{camera}/{file}")
    if found is None:
        return None
    base = root.resolve()
    if found.parent == base / camera:
        copies = sorted(found.parent.glob(f"[!.@]*/{file}"))
        found = next((path for path in copies if path.parent.name != REFERENCE), found)
    return found.relative_to(base).as_posix()


@exclusive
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
    # A clip without a Reveal photo is named itself, and its frame has to come along.
    for name in (photo_of(source.name), video_of(source.name)):
        sibling = source.with_name(name)
        if sibling.is_file() and old_dir != target_dir:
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


def _content(folder: Path) -> list[Path]:
    """What is in a folder, unless somebody has just deleted it."""
    try:
        return list(folder.iterdir())
    except FileNotFoundError:
        return []


def camera_names(root: Path) -> list[str]:
    """The names of those folders."""
    return [path.name for path in camera_folders(root)]


@exclusive
def find_photos(
    root: Path,
    cameras: Iterable[str] | None,
    since: str | None,
    until: str | None,
) -> list[str]:
    """List archive-relative photos, and clips without one, by the time they were
    taken. Reference photos are left out."""
    base = root.resolve()
    wanted = None if cameras is None else set(cameras)
    found = []
    for camera_dir in camera_folders(root):
        if wanted is not None and camera_dir.name not in wanted:
            continue
        photos = set()
        for path in (*camera_dir.rglob(f"*{PHOTO}"), *camera_dir.rglob(f"*{VIDEO}")):
            if photo_of(path.name) in photos:
                continue  # A clip; it is looked at with its photo.
            photos.add(path.name)
            relative = path.relative_to(base)
            folders = relative.parts[1:-1]
            if REFERENCE in folders or any(p.startswith((".", "@")) for p in folders):
                continue
            date = capture_date(path.name)
            if (since and (not date or date < since)) or (until and (not date or date > until)):
                continue
            found.append((sort_key(path.name), relative.as_posix()))
    return [relative for _, relative in sorted(found)]


def camera_reference(root: Path, camera_folder: str) -> tuple[list[str], str]:
    """The two newest reference photos and the notes in <camera>/reference/."""
    base = root.resolve()
    ref_dir = base / camera_folder / REFERENCE
    if not ref_dir.is_dir():
        return [], ""
    photos = [p for p in ref_dir.iterdir() if p.suffix.lower() in (".jpg", ".jpeg", ".png")]
    # Scenes change with the seasons: the newest ones count.
    photos.sort(key=_taken_or_written, reverse=True)
    notes_file = ref_dir / "scene.txt"
    notes = notes_file.read_text(encoding="utf-8").strip() if notes_file.is_file() else ""
    return [p.relative_to(base).as_posix() for p in photos[:2]], notes


def _taken_or_written(path: Path) -> datetime:
    return capture_time(path.name) or datetime.fromtimestamp(path.stat().st_mtime)


class ReviewList(NamedTuple):
    """What the review screen needs to know about the archive."""

    photos: list[str]  # Waiting for a person, newest first.
    videos: set[str]  # Those of them that have a clip.
    labels: list[str]
    cameras: list[str]


@exclusive
def list_review(root: Path, own: set[str]) -> ReviewList:
    """Look through the camera folders in `own`."""
    base = root.resolve()
    photos: list[str] = []
    videos: set[str] = set()
    labels = set(COMMON_LABELS)
    cameras = [camera_dir for camera_dir in camera_folders(root) if camera_dir.name in own]
    for camera_dir in cameras:
        for folder in _content(camera_dir):
            if folder.name == UNCERTAIN and folder.is_dir():
                for path in _content(folder):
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
                labels |= labels_of(folder.name)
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


@exclusive
def delete_old_false_positives(
    root: Path, days: int, today: str, own: set[str], keep: set[str]
) -> int:
    """Delete empty photos (and clips) captured more than `days` ago from the camera
    folders in `own`, except those with a name in `keep`.

    `today` is YYYY-MM-DD. Returns how many photos went.
    """
    cutoff = (datetime.fromisoformat(today) - timedelta(days=days)).date().isoformat()
    removed = 0
    for camera_dir in camera_folders(root):
        if camera_dir.name not in own:
            continue
        for photo in camera_dir.glob(f"{FALSE_POSITIVES}/*{PHOTO}"):
            captured = capture_date(photo.name)
            if captured is not None and captured < cutoff and photo.name not in keep:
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
            return self.folder != REFERENCE
        if what == SIGHTINGS:
            return bool(labels_of(self.folder))
        if what == UNSORTED:
            return self.folder is None or self.folder in LEGACY_FOLDERS
        return what == self.folder or what in labels_of(self.folder)


@exclusive
def scan(root: Path) -> list[Item]:
    """Everything in the archive, newest first."""
    items: dict[tuple[str, str], Item] = {}
    for camera in camera_folders(root):
        for folder in (camera, *(path for path in _content(camera) if path.is_dir())):
            if folder.name.startswith((".", "@")):
                continue
            names = {path.name for path in _content(folder)}
            photos = {name.removesuffix(PHOTO) for name in names if name.endswith(PHOTO)}
            clips = {name.removesuffix(VIDEO) for name in names if name.endswith(VIDEO)}
            for stem in photos | clips:
                taken = capture_time(stem)
                item = Item(
                    taken.isoformat() if taken else "",
                    camera.name,
                    stem,
                    None if folder == camera else folder.name,
                    stem in photos,
                    stem in clips,
                )
                if other := items.get((camera.name, stem)):
                    # Somebody moved the photo without its clip. They are still one.
                    item = (item if item.has_photo else other)._replace(
                        has_photo=item.has_photo or other.has_photo,
                        has_clip=item.has_clip or other.has_clip,
                    )
                items[camera.name, stem] = item
    return sorted(items.values(), key=lambda item: item[:3], reverse=True)


def newest_label(root: Path) -> str:
    """When the newest photo with a label was taken, or "" when none has one."""
    undecided = (None, UNCERTAIN, REFERENCE, *LEGACY_FOLDERS)
    return next((item.taken for item in scan(root) if item.folder not in undecided), "")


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
    For a clip that is stored alone, it is the frame that stands in for the photo.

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
    if alone := next(camera_dir.rglob(f"*_{safe_name(video_id)}{VIDEO}"), None):
        return photo_of(alone.relative_to(base).as_posix()), True
    if not (photo := _still_of(camera_dir, video_id, uploaded)):
        return None, False
    return photo.relative_to(base).as_posix(), photo.with_name(video_of(photo.name)).exists()


def _still_of(camera_dir: Path, video_id: str, uploaded: datetime | None) -> Path | None:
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
    return best[1] if best else None


@exclusive
def pair_clips(
    root: Path, cameras: Iterable[str], decided: Callable[[str], bool]
) -> list[tuple[str, str]]:
    """Put clips that were stored alone next to their photo, which came later.

    `decided` tells whether the label of a photo has to stay. Returns the names of
    the frames that stood in for the photos, and of those photos.
    """
    base = root.resolve()
    pairs = []
    for camera in cameras:
        for clip in sorted((base / camera).rglob(f"*{VIDEO}")):
            alone = re.fullmatch(r"([\d-]{10}_[\d-]{8})_(.+)", clip.name.removesuffix(VIDEO))
            if "-V-" in clip.name or not alone or clip.parent.name == REFERENCE:
                continue
            uploaded = capture_time(clip.name)
            photo = _still_of(base / camera, alone.group(2), uploaded)
            if not photo or photo.with_name(video_of(photo.name)).exists():
                continue
            if uploaded and uploaded - capture_time(photo.name) > SAME_CLIP:
                continue  # Probably from another card with the same numbers.
            relative = photo.relative_to(base).as_posix()
            seen = labels_of(folder_of(clip.relative_to(base).as_posix()))
            known = labels_of(folder_of(relative))
            if seen - known and not decided(relative):  # What the clip shows counts, too.
                photo = base / move_to_category(root, relative, category_folder(seen | known))
            clip.replace(photo.with_name(video_of(photo.name)))
            clip.with_name(photo_of(clip.name)).unlink(missing_ok=True)
            if clip.parent != base / camera and not any(clip.parent.iterdir()):
                clip.parent.rmdir()
            pairs.append((photo_of(clip.name), photo.name))
    return pairs


def earlier_folder(root: Path, camera_id: str, name: str) -> str | None:
    """The folder that has photos of a camera: the one with its present name, or else
    that of an earlier name."""
    if name in camera_names(root):
        return name
    pattern = f"*_{safe_name(camera_id)}-*{PHOTO}"
    return next((c.name for c in camera_folders(root) if any(c.rglob(pattern))), None)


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
            if clip.parent.name == REFERENCE:
                continue  # A person chose the still of this one.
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


@exclusive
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


@exclusive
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
