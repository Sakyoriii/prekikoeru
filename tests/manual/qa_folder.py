"""Web 的「添加文件夹」/拖入文件夹：是否展开成里面的压缩包。"""

from __future__ import annotations

import shutil
import sys
import time
import zipfile
from pathlib import Path

ROOT = Path(r"H:\dsh_workspace\prekikoeru-next-v2")
sys.path.insert(0, str(ROOT / "src"))

from prekikoeru.app.runtime import Runtime  # noqa: E402
from prekikoeru.engine.service import EngineService  # noqa: E402

BASE = Path(r"H:\dsh_workspace\prekikoeru-next-v2\tests\manual\run\folder")
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass


def main():
    if BASE.exists():
        shutil.rmtree(BASE)
    dump = BASE / "dump"
    dump.mkdir(parents=True)
    zip_path = dump / "RJ01000021_inside.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("track.wav", b"RIFF" + b"\0" * 1000)
    (dump / "readme.txt").write_text("x", encoding="utf-8")

    runtime = Runtime.create(root=BASE / "data", need_sevenzip=True, detect_interrupted=False)
    runtime.config.paths.output = str(BASE / "out")
    runtime.pipeline.output_root = Path(runtime.config.paths.output)
    runtime.config.deletion.mode = "keep"
    service = EngineService(runtime).attach()
    service.start()

    added = service.add_tasks([str(dump)])
    print("added:", added)
    snap = service.snapshot()
    for task in snap["tasks"]:
        print("task:", task["source"], task["state"], task["error"])
    tid = added["ids"][0]
    deadline = time.time() + 15
    while time.time() < deadline:
        snap = service.snapshot()
        task = next(t for t in snap["tasks"] if t["id"] == tid)
        if task["state"] in {"done", "failed", "needs_password", "needs_attention"}:
            print("final:", task["state"], task["error"], "source=", task["source"])
            break
        time.sleep(0.2)
    print("outputs:", [str(p.relative_to(BASE)) for p in (BASE / "out").rglob("*")] if (BASE / "out").exists() else [])
    runtime.close()


if __name__ == "__main__":
    main()
