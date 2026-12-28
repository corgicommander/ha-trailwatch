"""The helper process that runs the models, started by ../local_model.py.

    worker.py prepare <folder>         turns the downloaded files into the models
    worker.py serve <folder> [small]   answers requests; "small" saves memory

It reads one JSON request per line from standard input and answers with one
JSON line on standard output. It has no network port, and it ends when its
input is closed, so it can never outlive Home Assistant.

A separate process because the models need a lot of memory for a short time and
run native code: whatever goes wrong here cannot take Home Assistant down.
"""

from __future__ import annotations

import contextlib
import importlib.util
import json
import os
from pathlib import Path
import platform
import sys
import time
from typing import Any

HERE = Path(__file__).resolve().parent


def _load_package() -> str:
    """Make this folder importable on its own, without loading Home Assistant."""
    name = "trailwatch_speciesnet"
    spec = importlib.util.spec_from_file_location(
        name, HERE / "__init__.py", submodule_search_locations=[str(HERE)]
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return name


def _be_considerate() -> None:
    """Give way to Home Assistant for processor time and, if it runs out, memory."""
    with contextlib.suppress(OSError):
        os.nice(10)
    with contextlib.suppress(OSError):
        Path("/proc/self/oom_score_adj").write_text("1000", encoding="ascii")


def needed_memory() -> tuple[int, int]:
    """Free memory in MB that is needed at all, and for the faster settings.

    Newer ARM processors (Apple Silicon, Raspberry Pi 5) compute with 16-bit
    numbers, which takes half as much.
    """
    ncnn = importlib.import_module("ncnn")
    half = platform.machine() == "aarch64" and ncnn.cpu_support_arm_asimdhp()
    return (800, 1400) if half else (1500, 2600)


def free_memory(limits: Path = Path("/sys/fs/cgroup")) -> int | None:
    """Memory in MB this process could still get, or None when it cannot be told."""
    free = []
    with contextlib.suppress(OSError, ValueError, StopIteration):
        lines = Path("/proc/meminfo").read_text(encoding="ascii").splitlines()
        available = next(line for line in lines if line.startswith("MemAvailable:"))
        free.append(int(available.split()[1]) // 1024)
    with contextlib.suppress(OSError, ValueError):  # A container with a memory limit.
        limit = int((limits / "memory.max").read_text(encoding="ascii"))
        used = int((limits / "memory.current").read_text(encoding="ascii"))
        # Linux counts files that it keeps in memory, and drops them when needed.
        lines = (limits / "memory.stat").read_text(encoding="ascii").splitlines()
        details = dict(line.split() for line in lines)
        files = sum(int(details.get(key, 0)) for key in ("active_file", "inactive_file"))
        free.append((limit - used + files) // 1024**2)
    return min(free, default=None)


def prepare(package: str, models: Path) -> None:
    """Check and convert the downloads."""
    importlib.import_module(f"{package}.prepare").prepare(models)
    _answer({"ready": True})


def serve(package: str, models: Path) -> None:
    """Answer requests until the input closes."""
    engine_module = importlib.import_module(f"{package}.engine")
    images = importlib.import_module(f"{package}.images")
    memory, (least, enough) = free_memory(), needed_memory()
    if memory is not None and memory < least:
        raise MemoryError(f"only {memory} MB of memory is free; about {least} MB is needed")
    small = "small" in sys.argv or (memory is not None and memory < enough)
    engine = engine_module.Engine(models, max(1, min(4, os.cpu_count() or 1)), small=small)
    _answer({"ready": True, "small": small})
    for line in sys.stdin:
        request = json.loads(line)
        started = time.monotonic()
        photo, clip = request.get("photo"), request.get("clip")
        try:
            place = request.get("country"), request.get("region")
            if clip:
                result = engine.clip(clip, request["ffmpeg"], request["frames"], *place)
            elif photo:
                image, whole = images.load(photo)
                result = {**engine.photo(image, *place), "whole": whole}
            else:
                result = engine.photo(images.blank())
        except MemoryError:
            raise
        except Exception as err:  # One bad file must not end the process.
            # Where it is says more about its owner than about the problem.
            text = str(err).replace(str(photo or clip), "the file")
            _answer({"id": request["id"], "error": f"{type(err).__name__}: {text}"})
            continue
        result["seconds"] = round(time.monotonic() - started, 2)
        _answer({"id": request["id"], "result": result})


def _answer(message: dict[str, Any]) -> None:
    _OUTPUT.write(json.dumps(message) + "\n")
    _OUTPUT.flush()


if __name__ == "__main__":
    # Anything a library prints must not end up between the answers.
    _OUTPUT = os.fdopen(os.dup(1), "w", encoding="utf-8")
    os.dup2(2, 1)
    # Python put this folder first, where its files could hide others' modules.
    sys.path[:] = [p for p in sys.path if Path(p or ".").resolve() != HERE]
    try:
        _be_considerate()
        {"prepare": prepare, "serve": serve}[sys.argv[1]](_load_package(), Path(sys.argv[2]))
    except MemoryError as err:
        text = str(err) or "the memory of this computer ran out"
        _answer({"fatal": text, "out_of_memory": True})
        sys.exit(1)
    except Exception as err:
        _answer({"fatal": f"{type(err).__name__}: {err}"})
        sys.exit(1)
