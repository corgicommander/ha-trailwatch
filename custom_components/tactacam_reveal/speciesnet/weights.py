"""Turn the official PyTorch checkpoints into ncnn weights, without PyTorch.

PyTorch cannot be installed on Home Assistant OS, so the checkpoints are read
directly: a .pt file is a zip archive with one pickle that describes the model
and one raw file per tensor. Nothing named in the pickle is ever imported or
run; every class in it is replaced by an inert stand-in.
"""

from __future__ import annotations

from collections.abc import Callable
import pickle
import struct
from typing import Any, BinaryIO
import zipfile

import numpy as np

_DTYPES = {
    "HalfStorage": "<f2",
    "FloatStorage": "<f4",
    "DoubleStorage": "<f8",
    "LongStorage": "<i8",
    "IntStorage": "<i4",
    "BoolStorage": "?",
}
# ncnn's marker for a weight blob stored as 16-bit floats.
_FP16_TAG = struct.pack("<I", 0x01306B47)

Reader = Callable[[], np.ndarray]


class _Inert:
    """Stand-in for any class or function the checkpoint refers to."""

    def __new__(cls, *args: Any, **kwargs: Any) -> _Inert:
        return object.__new__(cls)

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.args = args

    def __setstate__(self, state: Any) -> None:
        if isinstance(state, dict):
            self.__dict__.update(state)

    def __setitem__(self, key: Any, value: Any) -> None:
        """Accept dict items of a pickled dict subclass."""

    def append(self, item: Any) -> None:
        """Accept items of a pickled list subclass."""

    def extend(self, items: Any) -> None:
        """Accept items of a pickled list subclass."""


class Checkpoint(pickle.Unpickler):
    """Reads the module tree of a PyTorch checkpoint; tensors load on demand."""

    def __init__(self, path: str) -> None:
        self._zip = zipfile.ZipFile(path)
        index = next(n for n in self._zip.namelist() if n.endswith("/data.pkl"))
        self._folder = index.removesuffix("data.pkl")
        super().__init__(self._zip.open(index), encoding="utf-8")

    def find_class(self, module: str, name: str) -> Any:
        if module == "collections" and name == "OrderedDict":
            return dict
        if module == "torch._utils" and name == "_rebuild_tensor_v2":
            return self._tensor
        if module == "torch._utils" and name == "_rebuild_parameter":
            return lambda data, *_: data
        if module == "torch" and name in _DTYPES:
            return _DTYPES[name]
        return type(name, (_Inert,), {})

    def persistent_load(self, pid: Any) -> tuple[Any, str]:
        _, dtype, key, *_ = pid
        return dtype, key

    def _tensor(self, storage: Any, offset: int, size: Any, stride: Any, *_: Any) -> Reader:
        dtype, key = storage

        def read() -> np.ndarray:
            flat = np.frombuffer(self._zip.read(f"{self._folder}data/{key}"), dtype)[offset:]
            strides = [step * flat.itemsize for step in stride]
            return np.lib.stride_tricks.as_strided(flat, tuple(size), strides).copy()

        return read


def tensors(root: Any) -> dict[str, Reader]:
    """Every parameter and buffer below a pickled module, by its dotted name."""
    found: dict[str, Reader] = {}

    def walk(state: dict[str, Any], prefix: str) -> None:
        for group in ("_parameters", "_buffers"):
            for name, reader in (state.get(group) or {}).items():
                if callable(reader):
                    found[f"{prefix}{name}"] = reader
        for name, child in (state.get("_modules") or {}).items():
            walk(getattr(child, "__dict__", {}), f"{prefix}{name}.")

    # A traced module (torch.fx) is stored as a function call with its contents.
    walk(root.args[0] if getattr(root, "args", ()) else root.__dict__, "")
    return found


def write_blob(out: BinaryIO, weight: np.ndarray, bias: np.ndarray | None) -> None:
    """Append one layer's weights the way ncnn reads them."""
    data = weight.astype("<f2").tobytes()
    out.write(_FP16_TAG + data + b"\0" * (-len(data) % 4))
    if bias is not None:
        out.write(bias.astype("<f4").tobytes())


def convert_detector(checkpoint: str, param: str, out: BinaryIO) -> None:
    """MegaDetector: each ncnn layer is named after its checkpoint module."""
    source = tensors(Checkpoint(checkpoint).load()["model"])
    for line in param.splitlines():
        if not line.startswith("Convolution "):
            continue
        name = line.split()[1]
        if f"{name}.weight" in source:  # The output layers have no batch norm.
            weight, bias = source[f"{name}.weight"](), source[f"{name}.bias"]()
        else:
            weight, bias = _fold_batch_norm(source, name)
        write_blob(out, weight, bias)


def convert_classifier(checkpoint: str, param: str, out: BinaryIO) -> None:
    """The species classifier: its layers are named after their modules, too."""
    source = tensors(Checkpoint(checkpoint).load())
    for line in param.splitlines():
        kind, name, *_ = [*line.split(), "", ""]
        if kind in ("Convolution", "ConvolutionDepthWise"):
            write_blob(out, source[f"{name}.weight"](), source[f"{name}.bias"]())
        elif kind == "InnerProduct":  # The last layer; its numbers are constants.
            weight, bias = (source[f"{name}.onnx_initializer_{n}"]() for n in (135, 136))
            write_blob(out, weight.T, bias)


def _fold_batch_norm(source: dict[str, Reader], name: str) -> tuple[np.ndarray, np.ndarray]:
    """Fold a convolution's batch normalization into its weights."""
    weight = source[f"{name}.conv.weight"]().astype(np.float64)
    gamma, beta, mean, variance = (
        source[f"{name}.bn.{key}"]().astype(np.float64)
        for key in ("weight", "bias", "running_mean", "running_var")
    )
    scale = gamma / np.sqrt(variance + 1e-3)
    return (weight * scale[:, None, None, None]).astype(np.float32), beta - mean * scale
