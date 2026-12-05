"""真实 mp4 隐写包：7z -t# 取出 2.zip，再由子任务解出 a.txt。"""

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

BASE = Path(r"H:\dsh_workspace\prekikoeru-next-v2\tests\manual\run\stego-real")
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
        zf.writestr("a.txt", "hello stego")
    payload = inner.read_bytes()
    hidden = BASE / "hidden.mp4"
    hidden.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 100000 + payload)

    runtime = Runtime.create(root=BASE / "data", need_sevenzip=True, detect_interrupted=False)
    runtime.config.paths.output = str(BASE / "out")
    runtime.config.paths.recycle = str(BASE / "recycle")
    runtime.pipeline.output_root = Path(runtime.config.paths.output)
    runtime.config.deletion.mode = "recycle"
    runtime.config.deletion.after_inner = True
    service = EngineService(runtime).attach()
    service.start()
    tid = service.add_tasks([str(hidden)])["ids"][0]

    end = time.time() + 30
    states = []
    while time.time() < end:
        tasks = service.snapshot()["tasks"]
        states = [(t["name"], t["state"], t["parentId"]) for t in tasks]
        if tasks and all(t["state"] in {"done", "failed", "needs_attention", "needs_password"} for t in tasks):
            break
        time.sleep(0.2)
    print("tasks:", states)
    out = BASE / "out"
    names = [str(p.relative_to(out)) for p in out.rglob("*")] if out.exists() else []
    print("output:", names)
    found = next(out.rglob("a.txt"), None) if out.exists() else None
    print("a.txt content:", found.read_text(errors="replace") if found else None)
    print("recycle:", [str(p.relative_to(BASE / "recycle")) for p in (BASE / "recycle").rglob("*")] if (BASE / "recycle").exists() else [])
    runtime.close()


if __name__ == "__main__":
    main()
