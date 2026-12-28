"""The parts of the built-in model that work without its weights."""

from __future__ import annotations

import io
import itertools
import json
import os
from pathlib import Path
import pickle
import stat
import sys
import tarfile
import types
import zipfile

import numpy as np
from PIL import Image
import pytest

from custom_components.tactacam_reveal.speciesnet import (
    clips,
    detector,
    images,
    prepare,
    weights,
    worker,
)
from custom_components.tactacam_reveal.speciesnet.engine import telling
from custom_components.tactacam_reveal.speciesnet.ensemble import (
    ANIMAL,
    BLANK,
    HUMAN,
    VEHICLE,
    Ensemble,
)
from custom_components.tactacam_reveal.speciesnet.files import (
    CLASSIFIER,
    DETECTOR,
    MODEL_FILES,
    READY,
    checksum,
    discard_damaged,
    is_ready,
)
from custom_components.tactacam_reveal.speciesnet.places import country_code, region_code

DEER = "d1;mammalia;artiodactyla;cervidae;odocoileus;virginianus;white-tailed deer"
MULE_DEER = "d2;mammalia;artiodactyla;cervidae;odocoileus;hemionus;mule deer"
GENUS = "g1;mammalia;artiodactyla;cervidae;odocoileus;;odocoileus species"
FAMILY = "f1;mammalia;artiodactyla;cervidae;;;cervidae family"
LABELS = [BLANK, HUMAN, VEHICLE, DEER, MULE_DEER]


# ------------------------------------------------------------------- decisions


@pytest.fixture
def ensemble() -> Ensemble:
    """A tiny world in which mule deer do not live in Pennsylvania."""
    geofence = {"mammalia;artiodactyla;cervidae;odocoileus;hemionus": {"allow": {"USA": ["CO"]}}}
    return Ensemble(LABELS, [*LABELS, GENUS, FAMILY], geofence)


def scores(**by_name: float) -> np.ndarray:
    """Probabilities by the last word of a label."""
    return np.array([by_name.get(label.rsplit(";", 1)[1].split(" ")[0], 0.0) for label in LABELS])


@pytest.mark.parametrize(
    ("kind", "confidence", "odds", "answer", "source"),
    [
        ("human", 0.9, {"blank": 0.9}, HUMAN, "detector"),
        ("human", 0.4, {"human": 0.8}, HUMAN, "classifier"),
        ("vehicle", 0.9, {"blank": 0.5}, VEHICLE, "detector"),
        ("animal", 0.9, {"white-tailed": 0.95}, DEER, "classifier"),
        ("animal", 0.1, {"blank": 0.8}, BLANK, "classifier"),
        # Neither deer is sure enough, but both together are deer.
        ("animal", 0.9, {"white-tailed": 0.4, "mule": 0.4}, GENUS, "classifier+rollup_to_genus"),
        # There are no mule deer here.
        ("animal", 0.9, {"mule": 0.9}, FAMILY, "classifier+geofence+rollup_to_family"),
    ],
)
def test_decisions(ensemble, kind, confidence, odds, answer, source) -> None:
    """Detector, classifier, relatives and region are weighed as SpeciesNet does it."""
    decided = ensemble.decide(kind, confidence, scores(**odds), "USA", "PA")
    assert (decided.label, decided.source) == (answer, source)


def test_region(ensemble) -> None:
    """The same photo in Colorado, and without a place."""
    mule = scores(mule=0.9)
    assert ensemble.decide("animal", 0.9, mule, "USA", "CO").label == MULE_DEER
    assert ensemble.decide("animal", 0.9, mule).label == MULE_DEER


def test_only_the_best_guesses_are_added_up() -> None:
    """Many unlikely birds do not make a turtle a bird."""
    birds = [f"b{n};aves;order{n};family{n};genus{n};species{n};bird {n}" for n in range(12)]
    bird = "b;aves;;;;;bird"
    names = Ensemble(birds, [*birds, bird], {})
    decided = names.decide("animal", 0.8, np.array([0.08] * 12))
    assert (decided.label, decided.source) == (ANIMAL, "detector")
    decided = names.decide("animal", 0.8, np.array([0.3, 0.2, 0.2] + [0.01] * 9))
    assert (decided.label, round(decided.score, 2)) == (bird, 0.72)


@pytest.mark.parametrize(
    ("text", "code"),
    [("US", "USA"), ("usa", "USA"), (" de ", "DEU"), ("United States", None), ("", None)],
)
def test_country(text, code) -> None:
    """Home Assistant uses two letters, SpeciesNet three."""
    assert country_code(text) == code


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("tx", "TX"),
        ("US-TX", "TX"),
        ("Texas", "TX"),
        ("new york", "NY"),
        ("Bavaria", None),
        # With one that does not exist, the model would rule out nearly every animal.
        ("US", None),
        ("PN", None),
    ],
)
def test_state(text, code) -> None:
    """However a state is written."""
    assert region_code(text) == code


def test_most_telling_frame() -> None:
    """Anything alive beats an empty frame, and a name beats 'an animal'."""

    def frame(kind, score, *ranks):
        return {"kind": kind, "score": score, "taxonomy": dict(enumerate(ranks))}

    order = [
        frame("blank", 0.99),
        frame("vehicle", 0.9),
        frame("human", 0.9),
        frame("animal", 0.9),
        frame("animal", 0.8, "mammalia", "cervidae"),
    ]
    assert max(order, key=telling) is order[-1]
    assert [telling(a) < telling(b) for a, b in itertools.pairwise(order)] == [True] * 4


# ---------------------------------------------------------------------- images


def test_resize() -> None:
    """Bilinear with half-pixel centres and no smoothing, like OpenCV."""
    image = np.arange(4, dtype=np.uint8).reshape(1, 4, 1) * 10
    assert images.resize(image, 8, 1)[0, :, 0].tolist() == [0, 2.5, 7.5, 12.5, 17.5, 22.5, 27.5, 30]
    assert images.resize(image, 2, 1)[0, :, 0].tolist() == [5, 25]


def test_load(tmp_path) -> None:
    """Rotated photos are put upright, and cut-off ones are still used."""
    exif = Image.Exif()
    exif[0x0112] = 6
    Image.new("RGB", (80, 40), "red").save(tmp_path / "a.jpg", exif=exif)
    image, whole = images.load(str(tmp_path / "a.jpg"))
    assert (image.shape, whole) == ((80, 40, 3), True)
    Image.effect_noise((400, 300), 80).save(tmp_path / "b.jpg")
    content = (tmp_path / "b.jpg").read_bytes()
    (tmp_path / "b.jpg").write_bytes(content[: len(content) // 2])
    image, whole = images.load(str(tmp_path / "b.jpg"))
    assert (image.shape, whole) == ((300, 400, 3), False)
    # Some cameras leave out the end marker. Nothing of the picture is missing then.
    assert content.endswith(b"\xff\xd9")
    (tmp_path / "b.jpg").write_bytes(content[:-2])
    assert images.load(str(tmp_path / "b.jpg"))[1]
    (tmp_path / "c.jpg").write_bytes(b"<html>")
    with pytest.raises(OSError, match="cannot identify"):
        images.load(str(tmp_path / "c.jpg"))
    assert images.load(str(tmp_path / "a.jpg"))[1]


def test_detector() -> None:
    """One box of each kind comes out where the network saw it."""

    class Net:
        def run(self, values, outputs):
            assert values.shape == (3, 768, 1280)
            maps = [np.full((24, 768 // s, 1280 // s), -20.0) for s in (8, 16, 32, 64)]
            for kind, x in enumerate((2, 8)):  # In the coarsest map, middle anchor.
                cell = maps[3][8:16, 5, x]
                cell[:5] = 0, 0, 0, 0, 5
                cell[5 + kind] = 5
            return maps

    found = detector.detect(Net(), np.zeros((1080, 1920, 3), np.uint8))
    assert [d.kind for d in found] == ["animal", "human"]
    assert found[0].confidence == pytest.approx(0.9866, abs=1e-3)
    # Centre (2.5, 5.5) * 64 = (160, 352), minus 24 pixels of padding, times 1.5.
    box = found[0]
    assert box.top == round((352 - 190 - 24) * 1.5)
    assert (box.left, box.right) == (0, round((160 + 369.5) * 1.5))


# ----------------------------------------------------------------------- clips


@pytest.fixture
def ffmpeg(tmp_path) -> str:
    """Writes as many pictures as the clip's name says."""
    tool = tmp_path / "ffmpeg"
    tool.write_text(
        f"#!{sys.executable}\n"
        "import pathlib, sys\n"
        "count = int(pathlib.Path(sys.argv[sys.argv.index('-i') + 1]).stem)\n"
        "if not count: sys.exit('Invalid data found')\n"
        "for i in range(count): pathlib.Path(sys.argv[-1] % (i + 1)).write_bytes(b'x')\n"
    )
    tool.chmod(tool.stat().st_mode | stat.S_IXUSR)
    return str(tool)


def test_stills(tmp_path, ffmpeg) -> None:
    """Spread over the clip, away from its first and last moment."""
    out = tmp_path / "out"
    out.mkdir()
    found = clips.stills(ffmpeg, "30.mp4", out, 6)
    assert [seconds for _, seconds in found] == [1.0, 3.5, 6.0, 8.5, 11.0, 13.5]
    assert found[0][0].name == "0003.jpg"


def test_short_and_damaged_clips(tmp_path, ffmpeg) -> None:
    """Fewer pictures than asked for, or none."""
    for folder in ("a", "b"):
        (tmp_path / folder).mkdir()
    assert len(clips.stills(ffmpeg, "2.mp4", tmp_path / "a", 6)) == 2
    with pytest.raises(ValueError, match="Invalid data"):
        clips.stills(ffmpeg, "0.mp4", tmp_path / "b", 6)


# --------------------------------------------------------------------- weights


class _Storage:
    """Marks a tensor's data, which PyTorch keeps outside the pickle."""

    def __init__(self, key: str) -> None:
        self.key = key


@pytest.fixture
def save(tmp_path, monkeypatch):
    """Write a checkpoint the way PyTorch does, without PyTorch."""
    torch, utils = types.ModuleType("torch"), types.ModuleType("torch._utils")

    class FloatStorage:
        """Stands for 32-bit numbers."""

    def _rebuild_tensor_v2(*args):
        """Called by PyTorch when it loads a tensor."""

    FloatStorage.__module__, FloatStorage.__qualname__ = "torch", "FloatStorage"
    _rebuild_tensor_v2.__module__ = "torch._utils"
    _rebuild_tensor_v2.__qualname__ = "_rebuild_tensor_v2"
    torch.FloatStorage, utils._rebuild_tensor_v2 = FloatStorage, _rebuild_tensor_v2
    monkeypatch.setitem(sys.modules, "torch", torch)
    monkeypatch.setitem(sys.modules, "torch._utils", utils)

    class Tensor:
        def __init__(self, values: np.ndarray, key: str) -> None:
            self.values, self.key = values, key

        def __reduce__(self):
            strides = tuple(s // 4 for s in self.values.strides)
            return _rebuild_tensor_v2, (
                _Storage(self.key),
                0,
                self.values.shape,
                strides,
                False,
                {},
            )

    class Pickler(pickle.Pickler):
        def persistent_id(self, obj):
            if isinstance(obj, _Storage):
                return "storage", FloatStorage, obj.key, "cpu", 0
            return None

    def write(root, arrays):
        path = tmp_path / "model.pt"
        with zipfile.ZipFile(path, "w") as archive:
            pickled = io.BytesIO()
            Pickler(pickled, protocol=2).dump(root(Tensor))
            archive.writestr("model/data.pkl", pickled.getvalue())
            for key, values in arrays.items():
                archive.writestr(f"model/data/{key}", values.astype("<f4").tobytes())
        return str(path)

    return write


class Module:
    """Something with parameters and children, like a PyTorch module."""

    def __init__(self, parameters=None, modules=None) -> None:
        self._parameters, self._buffers = parameters or {}, {}
        self._modules = modules or {}


def test_convert(save) -> None:
    """Weights as 16-bit floats, padded to four bytes, with the batch norm folded in."""
    arrays = {"0": np.arange(3.0).reshape(3, 1, 1, 1), "1": np.full(3, 2.0), "2": np.zeros(3)}
    arrays |= {"3": np.ones(3), "4": np.full(3, 4.0 - 1e-3), "5": np.array([7.0])}

    def root(tensor):
        def make(key):
            return tensor(arrays[key].astype("<f4"), key)

        norm = Module({"weight": make("1"), "bias": make("2")})
        norm._buffers = {"running_mean": make("3"), "running_var": make("4")}
        conv = Module(modules={"conv": Module({"weight": make("0")}), "bn": norm})
        last = Module({"weight": make("5"), "bias": make("5")})
        return {"model": Module(modules={"model": Module(modules={"0": conv, "1": last})})}

    graph = """7767517
3 3
Input in0 0 1 in0
Convolution model.0 1 1 in0 1 0=3
Convolution model.1 1 1 1 out0 0=1"""
    out = io.BytesIO()
    weights.convert_detector(save(root, arrays), graph, out)
    data = out.getvalue()
    assert data[:4] == b"\x47\x6b\x30\x01"
    assert np.frombuffer(data[4:10], "<f2").tolist() == [0, 1, 2]  # times 2 / sqrt(4)
    assert np.frombuffer(data[12:24], "<f4").tolist() == [-1, -1, -1]
    assert np.frombuffer(data[28:30], "<f2").tolist() == [7]
    assert np.frombuffer(data[32:], "<f4").tolist() == [7]


def test_checkpoint_runs_nothing(tmp_path) -> None:
    """A pickle can name any function; here it is only data."""

    class Evil:
        def __reduce__(self):
            return os.system, (f"touch {tmp_path / 'owned'}",)

    with zipfile.ZipFile(tmp_path / "evil.pt", "w") as archive:
        archive.writestr("evil/data.pkl", pickle.dumps({"model": Evil()}, protocol=2))
    loaded = weights.Checkpoint(str(tmp_path / "evil.pt")).load()
    assert weights.tensors(loaded["model"].__class__()) == {}
    assert not (tmp_path / "owned").exists()


# --------------------------------------------------------------------- prepare


@pytest.fixture
def downloads(tmp_path, monkeypatch) -> Path:
    """Downloaded files; converting them just copies them."""
    folder = tmp_path / "models"
    folder.mkdir()
    (folder / DETECTOR.name).write_bytes(b"detector")
    parts = {
        "info.json": json.dumps(
            {"classifier": "c.pt", "classifier_labels": "l", "taxonomy": "t", "geofence": "g"}
        ).encode(),
        "c.pt": b"classifier",
        "l": b"a label\n" * 2498,
        "t": b"taxonomy",
        "g": b"{}",
    }
    with tarfile.open(folder / CLASSIFIER.name, "w:gz") as archive:
        for name, content in parts.items():
            member = tarfile.TarInfo(name)
            member.size = len(content)
            archive.addfile(member, io.BytesIO(content))

    def copy(checkpoint, graph, out):
        assert graph.startswith("7767517")
        out.write(Path(checkpoint).read_bytes())

    monkeypatch.setattr(prepare, "convert_detector", copy)
    monkeypatch.setattr(prepare, "convert_classifier", copy)
    monkeypatch.setattr(prepare, "checksum", lambda path: path.read_bytes().decode())
    monkeypatch.setattr(
        prepare, "_SHA256", {"detector.bin": "detector", "classifier.bin": "classifier"}
    )
    return folder


def test_prepare(downloads) -> None:
    """Only what the engine needs is kept."""
    assert not is_ready(downloads)
    prepare.prepare(downloads)
    assert is_ready(downloads)
    assert sorted(path.name for path in downloads.iterdir()) == [
        "classifier.bin",
        "detector.bin",
        "geofence.json",
        "labels.txt",
        "ready-1",
        "taxonomy.txt",
    ]


def test_file_that_was_damaged_later(downloads, monkeypatch) -> None:
    """Everything is made again if a file is not what it was."""
    monkeypatch.undo()
    folder = downloads
    for name in MODEL_FILES:
        (folder / name).write_bytes(name.encode())
    assert not discard_damaged(folder)  # Not ready in the first place.
    checksums = {name: checksum(folder / name) for name in MODEL_FILES}
    (folder / READY).write_text(json.dumps(checksums))
    assert not discard_damaged(folder)
    assert is_ready(folder)
    (folder / "labels.txt").write_bytes(b"half")
    assert discard_damaged(folder)
    assert not is_ready(folder)
    (folder / READY).write_bytes(b"")
    assert discard_damaged(folder)


def test_free_memory(tmp_path) -> None:
    """In a container with a limit. Files that Linux keeps in memory do not count."""
    megabyte = 1024**2
    (tmp_path / "memory.max").write_text(f"{100 * megabyte}\n")
    (tmp_path / "memory.current").write_text(f"{99 * megabyte}\n")
    (tmp_path / "memory.stat").write_text(
        f"anon {9 * megabyte}\nactive_file {30 * megabyte}\ninactive_file {60 * megabyte}\n"
    )
    assert worker.free_memory(tmp_path) == 91
    (tmp_path / "memory.max").write_text("max\n")
    assert worker.free_memory(tmp_path) != 91


@pytest.mark.parametrize(
    ("machine", "half", "memory"),
    [
        ("aarch64", 1024, (800, 1400)),  # Apple Silicon, Raspberry Pi 5.
        ("aarch64", 0, (1500, 2600)),  # Raspberry Pi 4.
        ("x86_64", 0, (1500, 2600)),
    ],
)
def test_needed_memory(monkeypatch, machine, half, memory) -> None:
    """Processors that compute with 16-bit numbers need half as much."""
    ncnn = types.SimpleNamespace(cpu_support_arm_asimdhp=lambda: half)
    monkeypatch.setitem(sys.modules, "ncnn", ncnn)
    monkeypatch.setattr(worker.platform, "machine", lambda: machine)
    assert worker.needed_memory() == memory


def test_damaged_download(downloads) -> None:
    """It is not used, and fetched again."""
    (downloads / DETECTOR.name).write_bytes(b"something else")
    with pytest.raises(ValueError, match="damaged"):
        prepare.prepare(downloads)
    assert not is_ready(downloads)
    assert not (downloads / DETECTOR.name).exists()
    assert (downloads / CLASSIFIER.name).exists()


def test_web_page_instead_of_the_archive(downloads) -> None:
    """For maintenance, for example. The other download is still good."""
    (downloads / CLASSIFIER.name).write_bytes(b"<html>Back soon</html>")
    with pytest.raises(tarfile.ReadError):
        prepare.prepare(downloads)
    assert {path.name for path in downloads.iterdir()} == {DETECTOR.name}


def test_disk_full(downloads, monkeypatch) -> None:
    """That is no reason to download half a gigabyte again."""

    def full(*args):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(prepare, "convert_classifier", full)
    with pytest.raises(OSError, match="No space"):
        prepare.prepare(downloads)
    assert (downloads / DETECTOR.name).exists()
    # What was made so far can be made again, and would keep the disk full.
    assert {path.name for path in downloads.iterdir()} == {DETECTOR.name, CLASSIFIER.name}
