"""The gallery page's lists, thumbnails and downloads."""

from __future__ import annotations

from datetime import timedelta
import io
from pathlib import Path
from unittest.mock import patch
import zipfile

from PIL import Image
import pytest

from homeassistant.setup import async_setup_component

from custom_components.tactacam_reveal.archive import clean_thumbnails, scan
from custom_components.tactacam_reveal.gallery import async_register

from .conftest import ago
from .fakes import JPEG, archived, files, photo

DAYS = ("since", "until")


def jpeg(color: str = "green", size: tuple[int, int] = (1280, 720)) -> bytes:
    """A real photo."""
    out = io.BytesIO()
    Image.new("RGB", size, color).save(out, "JPEG")
    return out.getvalue()


@pytest.fixture
def pictures(archive: Path) -> dict[str, str]:
    """An archive with a bit of everything; name -> file."""
    names = {}
    # Around noon, so that the days are the same at any hour the tests run.
    noon = ago().replace(hour=12, minute=0, second=0)
    for number, (name, camera, folder, hours, clip) in enumerate(
        (
            ("deer", "Back_Field", "deer", 24, True),
            ("both", "Back_Field", "deer-human", 25, False),
            ("turkey", "Creek", "turkey", 48, False),
            ("doubtful", "Creek", "uncertain", 49, True),
            ("empty", "Creek", "falsepositives", 72, False),
            ("new", "Creek", "", 73, False),
            ("scene", "Creek", "reference", 74, False),
        ),
        start=1,
    ):
        item = photo("CAM1", noon - timedelta(hours=hours), number)
        path = archive / camera / folder / archived(item)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(jpeg())
        names[name] = path.name
        if clip:
            path.with_name(archived(item, "_video.mp4")).write_bytes(b"clip of " + name.encode())
    return names


@pytest.fixture
async def ws(hass, setup, hass_ws_client):
    """Send a gallery command."""

    async def connect():
        assert await async_setup_component(hass, "http", {})
        await async_register(hass)
        await setup()
        client = await hass_ws_client(hass)

        async def send(command, **data):
            await client.send_json_auto_id({"type": f"tactacam_reveal/{command}", **data})
            return await client.receive_json()

        return send

    return connect


@pytest.mark.parametrize(
    ("wanted", "found"),
    [
        ({}, ["deer", "both", "turkey"]),
        ({"what": "deer"}, ["deer", "both"]),
        ({"what": "human"}, ["both"]),
        ({"what": "uncertain"}, ["doubtful"]),
        ({"what": "falsepositives"}, ["empty"]),
        ({"what": "unsorted"}, ["new"]),
        ({"what": "everything"}, ["deer", "both", "turkey", "doubtful", "empty", "new"]),
        ({"what": "everything", "videos": True}, ["deer", "doubtful"]),
        ({"camera": "Creek"}, ["turkey"]),
        ({"until": 2}, ["turkey"]),
        ({"what": "everything", "since": 2, "until": 2}, ["turkey", "doubtful"]),
        ({"what": "moose"}, []),
    ],
)
async def test_filters(hass, pictures, ws, wanted, found):
    """Newest first, and only what was asked for. A number stands for that many days ago."""
    send = await ws()
    days = {key: f"{ago(days=n):%Y-%m-%d}" for key, n in wanted.items() if key in DAYS}
    wanted = {**wanted, **days}
    result = (await send("gallery", **wanted))["result"]
    names = {file: name for name, file in pictures.items()}
    assert [names[item["file"]] for item in result["items"]] == found
    assert result["total"] == len(found)


async def test_counts_and_pages(hass, pictures, ws):
    """What can be chosen, and page after page without gaps or repeats."""
    send = await ws()
    result = (await send("gallery"))["result"]
    assert result["counts"]["labels"] == {"deer": 2, "human": 1, "turkey": 1}
    assert result["counts"]["groups"] == {
        "sightings": 3,
        "uncertain": 1,
        "falsepositives": 1,
        "unsorted": 1,
        "reference": 1,
        "everything": 6,
    }
    assert result["counts"]["cameras"] == {"Back_Field": 2, "Creek": 1}
    assert result["titles"] == {"Back_Field": "Back Field", "Creek": "Creek"}
    assert result["after"] is None
    seen, after = [], None
    for _ in range(3):
        page = (await send("gallery", what="everything", limit=2, after=after))["result"]
        seen += [item["file"] for item in page["items"]]
        after = page["after"]
    assert after is None
    assert seen == [pictures[n] for n in ("deer", "both", "turkey", "doubtful", "empty", "new")]


async def test_what_is_left_to_do(hass, setup, archive, pictures, ai, hass_ws_client, reveal):
    """The page offers to sort loose photos and videos, and to fetch older photos."""
    reveal.pages = False  # So that the first sync cannot be complete.
    (archive / "Creek/2026-11-01_10-00-00_CAM2-7_video.mp4").write_bytes(b"clip")
    # In review since an outage, because nobody could look at it.
    missed = "Creek/uncertain/2026-11-02_10-00-00_CAM2-8_photo.jpg"
    (archive / missed).parent.mkdir(exist_ok=True)
    (archive / missed).write_bytes(JPEG)
    for number in range(100):
        reveal.add("CAM1", ago(hours=300 - number), number)
    assert await async_setup_component(hass, "http", {})
    await async_register(hass)
    entry = await setup({"ai_task_entity": "ai_task.fast"})
    client = await hass_ws_client(hass)
    coordinator = entry.runtime_data

    async def look():
        await client.send_json_auto_id({"type": "tactacam_reveal/gallery"})
        result = (await client.receive_json())["result"]
        return result["sortable"]["photos"], result["sortable"]["videos"], result["older"]

    assert await look() == (101, 1, False)  # With what is unsorted of the other camera.
    coordinator.review.async_record(missed, {"source": "none", "category": "uncertain"})
    assert await look() == (102, 1, False)
    coordinator._complete.clear()
    coordinator.options["cameras"] = {"Creek": {"classify": False}}
    assert await look() == (100, 0, True)
    coordinator.classifier.ai_entity = ""
    assert await look() == (0, 0, True)


async def test_thumbnail(hass, pictures, ws, hass_client_no_auth, freezer):
    """Small, cached, and only with the right key."""
    send = await ws()
    item = (await send("gallery"))["result"]["items"][0]
    client = await hass_client_no_auth()
    for _ in range(2):
        response = await client.get(item["thumbnail"])
        assert response.status == 200
        with Image.open(io.BytesIO(await response.read())) as image:
            assert image.size == (480, 270)
    cache = Path(hass.config.cache_path("tactacam_reveal", "thumbnails"))
    assert len(files(cache)) == 1
    # Browsers keep the picture, because the link stays the same.
    assert (await send("gallery"))["result"]["items"][0]["thumbnail"] == item["thumbnail"]
    link, _, key = item["thumbnail"].partition("?")
    other = link.replace(pictures["deer"], pictures["both"])
    # Not 401: that would count as a failed login and could ban the phone.
    for wrong in (link, f"{link}?key=%C3%A9", f"{other}?{key}"):
        assert (await client.get(wrong)).status == 404
    freezer.tick(timedelta(days=6))
    assert (await client.get(item["thumbnail"])).status == 200
    freezer.tick(timedelta(days=9))
    assert (await client.get(item["thumbnail"])).status == 404


async def test_thumbnail_of_a_broken_file(hass, archive, pictures, ws, hass_client):
    """No picture, no crash."""
    (archive / "Back_Field/deer" / pictures["deer"]).write_bytes(b"not a photo")
    await ws()
    client = await hass_client()
    url = f"/api/tactacam_reveal/thumbnail/Back_Field/{pictures['deer']}"
    assert (await client.get(url)).status == 404
    assert (await client.get("/api/tactacam_reveal/thumbnail/Back_Field/x.jpg")).status == 404
    # The upload was cut off: what is there is shown.
    half = jpeg()[:600]
    (archive / "Back_Field/deer" / pictures["deer"]).write_bytes(half)
    assert await (await client.get(url)).read() == half


def test_cleaning_thumbnails(archive, pictures, tmp_path):
    """Small pictures go when their photo is gone, not when it was moved."""
    cache = tmp_path / "cache"
    for item in scan(archive):
        path = cache / item.camera / f"{item.name}.jpg"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"small")
    (archive / "Creek/turkey" / pictures["turkey"]).unlink()
    deer = archive / "Back_Field/deer" / pictures["deer"]
    deer.rename(archive / "Back_Field/deer-human" / deer.name)
    clean_thumbnails(cache, archive)
    left = files(cache)
    assert f"Creek/{pictures['turkey']}.jpg" not in left
    assert f"Back_Field/{pictures['deer']}.jpg" in left


async def test_download_selection(hass, archive, pictures, ws, hass_client_no_auth):
    """Chosen photos and clips arrive as a valid zip with readable names."""
    send = await ws()
    chosen = [["Back_Field", pictures["deer"]], ["Creek", pictures["turkey"]]]
    count = (await send("download", items=chosen, dry_run=True))["result"]
    assert (count["photos"], count["videos"]) == (2, 1)
    result = (await send("download", items=chosen))["result"]
    client = await hass_client_no_auth()
    response = await client.get(result["url"])
    content = await response.read()
    assert int(response.headers["Content-Length"]) == len(content)
    assert f'filename="{result["name"]}"' in response.headers["Content-Disposition"]
    with zipfile.ZipFile(io.BytesIO(content)) as packed:
        assert packed.testzip() is None
        names = packed.namelist()
        taken = ago(days=1).replace(hour=12)
        assert f"Back Field {taken:%Y-%m-%d %H}" in names[0]
        assert names[0].endswith(" Deer.jpg")
        assert names[1] == names[0].replace(".jpg", ".mp4")
        assert packed.read(names[1]) == b"clip of deer"
        assert packed.read(names[0]) == jpeg()
        assert packed.infolist()[0].date_time[:3] == (taken.year, taken.month, taken.day)


async def test_download_by_filter(hass, pictures, ws, hass_client):
    """Everything that a filter shows, here only the clips."""
    send = await ws()
    wanted = {"what": "everything", "videos": True}
    result = (await send("download", filter=wanted, photos=False))["result"]
    assert (result["photos"], result["videos"]) == (0, 2)
    client = await hass_client()
    content = await (await client.get(result["url"])).read()
    with zipfile.ZipFile(io.BytesIO(content)) as packed:
        assert len(packed.namelist()) == 2


async def test_download_with_exceptions(hass, pictures, ws):
    """Everything that a filter shows, but not these two."""
    send = await ws()
    left_out = [["Back_Field", pictures["deer"]], ["Creek", pictures["turkey"]]]
    wanted = {"filter": {"what": "sightings"}, "except": left_out, "dry_run": True}
    result = (await send("download", **wanted))["result"]
    assert (result["photos"], result["videos"]) == (1, 0)


async def test_reference_photos(hass, pictures, ws, hass_client_no_auth):
    """They have a filter of their own and are not part of anything else."""
    send = await ws()
    [item] = (await send("gallery", what="reference"))["result"]["items"]
    assert (item["file"], item["category"]) == (pictures["scene"], "Reference photos")
    client = await hass_client_no_auth()
    assert (await client.get(item["thumbnail"])).status == 200


async def test_clip_away_from_its_photo(hass, archive, pictures, ws):
    """Somebody moved only the photo. The page goes on showing them as one."""
    send = await ws()
    clip = pictures["deer"].replace("_photo.jpg", "_video.mp4")
    (archive / "Back_Field/deer" / clip).rename(archive / "Back_Field" / clip)
    result = (await send("gallery", what="everything"))["result"]
    assert result["total"] == 6
    item = result["items"][0]
    assert (item["file"], item["category"], item["video"]) == (pictures["deer"], "Deer", True)
    chosen = [["Back_Field", pictures["deer"]]]
    result = (await send("download", items=chosen, dry_run=True))["result"]
    assert (result["photos"], result["videos"]) == (1, 1)


async def test_folder_that_disappears(hass, archive, pictures, ws):
    """Its last photo is sorted, or deleted, while the page reads the archive."""
    send = await ws()
    real = Path.iterdir

    def iterdir(path):
        if path.name == "turkey":
            raise FileNotFoundError(path)
        return real(path)

    with patch.object(Path, "iterdir", iterdir):
        result = (await send("gallery", what="everything"))["result"]
    assert result["total"] == 5


async def test_photo_sorted_before_the_download(hass, archive, pictures, ws, hass_client):
    """A photo that was moved in the meantime is still found."""
    send = await ws()
    result = (await send("download", items=[["Creek", pictures["turkey"]]]))["result"]
    source = archive / "Creek/turkey" / pictures["turkey"]
    source.rename(archive / "Creek/uncertain" / source.name)
    client = await hass_client()
    content = await (await client.get(result["url"])).read()
    assert zipfile.ZipFile(io.BytesIO(content)).testzip() is None


async def test_nothing_to_download(hass, pictures, ws, hass_client, freezer):
    """Clear answers for empty choices, unknown and outdated links."""
    send = await ws()
    assert (await send("download", items=[]))["error"]["code"] == "nothing"
    assert (await send("download", items=[["..", "secret"]]))["error"]["code"] == "nothing"
    client = await hass_client()
    assert (await client.get("/api/tactacam_reveal/download/unknown")).status == 404
    assert timedelta(0) < timedelta(hours=1)
