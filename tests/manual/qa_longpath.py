"""长路径（>260）真实 7z 解压/改名/回收站验证。"""

from __future__ import annotations

import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

ROOT = Path(r"H:\dsh_workspace\prekikoeru-next-v2")
SEVEN = Path(r"C:\Program Files\7-Zip\7z.exe")
sys.path.insert(0, str(ROOT / "src"))

from prekikoeru.app.runtime import Runtime  # noqa: E402
from prekikoeru.engine.service import EngineService  # noqa: E402

BASE = Path(r"H:\dsh_workspace\prekikoeru-next-v2\tests\manual\run\longpath")
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass


def main():
    if BASE.exists():
        shutil.rmtree(BASE)
    BASE.mkdir(parents=True)
    archive = BASE / "plain.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("a.txt", "long path ok")
    deep = BASE / "d" / ("x" * 80) / ("y" * 80) / ("z" * 80)
    try:
        deep.mkdir(parents=True)
    except OSError as err:
        print("SKIP cannot create deep dir:", err)
        return
    target = deep / "plain.zip"
    shutil.copy2(archive, target)
    print("archive len:", len(str(target)))

    runtime = Runtime.create(root=BASE / "data", need_sevenzip=True, detect_interrupted=False)
    runtime.config.paths.output = str(BASE / "out")
    runtime.config.paths.recycle = str(BASE / "recycle")
    runtime.pipeline.output_root = Path(runtime.config.paths.output)
    runtime.config.deletion.mode = "recycle"
    runtime.config.deletion.after_extract = True
    service = EngineService(runtime).attach()
    service.start()
    tid = service.add_tasks([str(target)])["ids"][0]
    end = time.time() + 40
    while time.time() < end:
        tasks = service.snapshot()["tasks"]
        if tasks and all(t["state"] in {"done", "failed", "needs_attention", "needs_password"} for t in tasks):
            break
        time.sleep(0.15)
    print("tasks:", [(t["name"], t["state"], t["error"]["code"] if t["error"] else None) for t in service.snapshot()["tasks"]])
    out = BASE / "out"
    print("output:", [str(p.relative_to(out)) for p in out.rglob("*")] if out.exists() else [])
    print("source exists:", target.exists())
    print("recycle:", [str(p.relative_to(BASE / "recycle")) for p in (BASE / "recycle").rglob("*")] if (BASE / "recycle").exists() else [])
    runtime.close()


if __name__ == "__main__":
    main()
