"""Stands in for speciesnet/worker.py: same protocol, no models.

What it does with a file depends on the file's name.
"""

import hashlib
import json
import os
from pathlib import Path
import signal
import sys
import time


def answer(**message):
    """Send one line."""
    print(json.dumps(message), flush=True)


FILES = ("detector.bin", "classifier.bin", "labels.txt", "taxonomy.txt", "geofence.json")
command, folder = sys.argv[1], Path(sys.argv[2])
if (folder / "no_start").exists():
    answer(fatal="MemoryError: only 300 MB of memory is free")
    sys.exit(1)
if command == "prepare":
    (folder / "prepared").write_text(" ".join(sorted(p.name for p in folder.iterdir())))
    for name in FILES:
        (folder / name).write_bytes(b"")
    (folder / "ready-1").write_text(json.dumps(dict.fromkeys(FILES, hashlib.sha256().hexdigest())))
    answer(ready=True)
    sys.exit()
if (folder / "detector.bin").read_bytes():
    answer(fatal="RuntimeError: Unable to load detector.bin")
    sys.exit(1)
answer(ready=True)
for line in sys.stdin:
    request = json.loads(line)
    name = request.get("photo") or request.get("clip") or ""
    if "crash" in name:
        print("Illegal instruction", file=sys.stderr, flush=True)
        os._exit(4)
    if "hang" in name:
        time.sleep(60)
    if "slow" in name:
        time.sleep(4)
    if "huge" in name or ("large" in name and "small" not in sys.argv):
        os.kill(os.getpid(), signal.SIGKILL)  # What Linux does when memory runs out.
    if "damaged" in name:
        answer(id=request["id"], error="UnidentifiedImageError: cannot identify image file")
        continue
    result = {
        "kind": "animal",
        "common_name": "white-tailed deer",
        "score": 0.95,
        "taxonomy": {"class": "mammalia", "genus": "odocoileus"},
        "detections": [{"label": "animal", "confidence": 0.9}],
        "pid": os.getpid(),
        "request": request,
        "seconds": 1.5,
    }
    answer(id=request["id"], result=result)
