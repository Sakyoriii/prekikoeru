"""设置里 pre 过滤 / afterExtract 是否真的生效（真实 7z）。"""

from __future__ import annotations

import shutil
import sys
import time
import zipfile
from pathlib import Path

ROOT = Path(r"H:\dsh_workspace\prekikoeru-next-v2")
sys.path.insert(0, str(ROOT / "src"))

from prekikoeru.app.runtime import Runtime  # noqa: E402
from prekikoeru.core.config import FilterRule  # noqa: E402
from prekikoeru.engine.service import EngineService  # noqa: E402

BASE = Path(r"H:\dsh_workspace\prekikoeru-next-v2\tests\manual\run\dead_settings")
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass


def main():
    if BASE.exists():
        shutil.rmtree(BASE)
    BASE.mkdir(parents=True)
    archive = BASE / "RJ01000041_dead.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("dropme.txt", "should be filtered before extraction")
        zf.writestr("keep.wav", b"RIFF" + b"\0" * 2000)

    runtime = Runtime.create(root=BASE / "data", need_sevenzip=True, detect_interrupted=False)
    runtime.config.paths.output = str(BASE / "out")
    runtime.config.paths.recycle = str(BASE / "recycle")
    runtime.pipeline.output_root = Path(runtime.config.paths.output)
    runtime.config.deletion.mode = "recycle"
    runtime.config.deletion.after_extract = True
    runtime.config.filters.pre = [FilterRule(enabled=True, pattern="dropme", description="test")]
    runtime.config.filters.post = []
    service = EngineService(runtime).attach()
    service.start()
    tid = service.add_tasks([str(archive)])["ids"][0]
    deadline = time.time() + 20
    state = None
    while time.time() < deadline:
        task = next(t for t in service.snapshot()["tasks"] if t["id"] == tid)
        state = task["state"]
        if state in {"done", "failed", "needs_attention", "needs_password"}:
            break
        time.sleep(0.2)
    print("state:", state)
    print("source archive still exists:", archive.exists())
    print("source moved to recycle:", archive.exists() is False and (BASE / "recycle").exists())
    out = BASE / "out"
    names = [p.name for p in out.rglob("*")] if out.exists() else []
    print("output names:", names)
    print("dropme still extracted:", any(name == "dropme.txt" for name in names))
    recycle_names = [p.name for p in (BASE / "recycle").rglob("*")] if (BASE / "recycle").exists() else []
    print("recycle names:", recycle_names)
    runtime.close()


if __name__ == "__main__":
    main()
