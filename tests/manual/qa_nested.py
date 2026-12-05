"""嵌套包 + recycle 模式：内层包是被移进回收站还是直接删除。"""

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

BASE = Path(r"H:\dsh_workspace\prekikoeru-next-v2\tests\manual\run\nested")
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass


def main():
    if BASE.exists():
        shutil.rmtree(BASE)
    BASE.mkdir(parents=True)
    inner = BASE / "inner.zip"
    with zipfile.ZipFile(inner, "w") as zf:
        zf.writestr("track.wav", b"RIFF" + b"\0" * 2000)
    outer = BASE / "outer.zip"
    with zipfile.ZipFile(outer, "w") as zf:
        zf.write(inner, "inner.zip")
        zf.writestr("readme.txt", "x")
    inner.unlink()

    runtime = Runtime.create(root=BASE / "data", need_sevenzip=True, detect_interrupted=False)
    runtime.config.paths.output = str(BASE / "out")
    runtime.config.paths.recycle = str(BASE / "recycle")
    runtime.pipeline.output_root = Path(runtime.config.paths.output)
    runtime.config.deletion.mode = "recycle"
    runtime.config.deletion.after_inner = True
    runtime.config.deletion.after_extract = False
    service = EngineService(runtime).attach()
    service.start()
    tid = service.add_tasks([str(outer)])["ids"][0]

    deadline = time.time() + 30
    while time.time() < deadline:
        snap = service.snapshot()
        tasks = snap["tasks"]
        states = [(t["name"], t["state"], t["parentId"]) for t in tasks]
        if tasks and all(t["state"] in {"done", "failed", "needs_attention", "needs_password"} for t in tasks):
            break
        time.sleep(0.3)
    print("tasks:", states)
    print("output tree:", [str(p.relative_to(BASE / "out")) for p in (BASE / "out").rglob("*")] if (BASE / "out").exists() else [])
    print("recycle tree:", [str(p.relative_to(BASE / "recycle")) for p in (BASE / "recycle").rglob("*")] if (BASE / "recycle").exists() else [])
    runtime.close()


if __name__ == "__main__":
    main()
