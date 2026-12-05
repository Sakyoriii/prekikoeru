"""Service 级自动暂停：批次结束后新任务必须 start 才跑。"""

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

BASE = Path(r"H:\dsh_workspace\prekikoeru-next-v2\tests\manual\run\autopause-service")
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass


def make_zip(path: Path, text: str):
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("a.txt", text)


def wait(service, tid, states=("done", "failed", "needs_attention", "needs_password"), timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        task = next((t for t in service.snapshot()["tasks"] if t["id"] == tid), None)
        if task and task["state"] in states:
            return task
        time.sleep(0.1)
    return None


def main():
    if BASE.exists():
        shutil.rmtree(BASE)
    BASE.mkdir(parents=True)
    one = BASE / "plain1.zip"
    two = BASE / "plain2.zip"
    make_zip(one, "one")
    make_zip(two, "two")

    runtime = Runtime.create(root=BASE / "data", need_sevenzip=True, detect_interrupted=False)
    runtime.config.paths.output = str(BASE / "out")
    runtime.pipeline.output_root = Path(runtime.config.paths.output)
    runtime.config.deletion.mode = "keep"
    runtime.config.renaming.make_icon = False
    service = EngineService(runtime).attach()
    service.start()

    tid = service.add_tasks([str(one)])["ids"][0]
    task = wait(service, tid)
    print("first:", task["state"], "session:", service.snapshot()["session"]["state"], "paused:", service.session()["state"])
    print("manager paused:", runtime.manager.is_paused())

    tid2 = service.add_tasks([str(two)])["ids"][0]
    time.sleep(0.8)
    task2 = next(t for t in service.snapshot()["tasks"] if t["id"] == tid2)
    print("second before start:", task2["state"])
    service.start()
    task2 = wait(service, tid2)
    print("second after start:", task2["state"] if task2 else None)
    runtime.close()


if __name__ == "__main__":
    main()
