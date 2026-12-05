"""真实分卷：只拖 .002 / 整组一起拖，是否归并成 .001 并成功解压。"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(r"H:\dsh_workspace\prekikoeru-next-v2")
sys.path.insert(0, str(ROOT / "src"))

from prekikoeru.app.runtime import Runtime  # noqa: E402
from prekikoeru.engine.service import EngineService  # noqa: E402

BASE = Path(r"H:\dsh_workspace\prekikoeru-next-v2\tests\manual\run\volumes")
SEVENZIP = r"C:\Program Files\7-Zip\7z.exe"

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass


def wait_done(service, tid, timeout=30):
    end = time.time() + timeout
    last = None
    while time.time() < end:
        snap = service.snapshot()
        task = next((t for t in snap["tasks"] if t["id"] == tid), None)
        if task and task["state"] != last:
            last = task["state"]
            print("  state:", task["state"], task["error"])
        if task and task["state"] in {"done", "failed", "needs_password", "needs_attention"}:
            return task
        time.sleep(0.2)
    return None


def main():
    if BASE.exists():
        shutil.rmtree(BASE)
    src = BASE / "src"
    src.mkdir(parents=True)
    payload = src / "payload"
    payload.mkdir()
    for i in range(4):
        (payload / f"track{i}.wav").write_bytes(os.urandom(1_500_000))
    archive = BASE / "voltest.7z"
    subprocess.run(
        [SEVENZIP, "a", "-v1m", "-mx1", str(archive), str(payload / "*")],
        check=True,
        stdout=subprocess.DEVNULL,
    )
    volumes = sorted(BASE.glob("voltest.7z.*"))
    print("volumes:", [v.name for v in volumes])

    root = BASE / "data"
    runtime = Runtime.create(root=root, need_sevenzip=True, detect_interrupted=False)
    runtime.config.paths.output = str(BASE / "out")
    runtime.pipeline.output_root = Path(runtime.config.paths.output)
    runtime.config.deletion.mode = "keep"
    service = EngineService(runtime).attach()
    service.start()

    # 只拖第二个卷
    result = service.add_tasks([str(volumes[1])])
    print("add-.002:", result)
    tid = result["ids"][0]
    task = wait_done(service, tid)
    print("final .002:", task["state"] if task else None, "source=", task["source"] if task else None)
    out_files = list((BASE / "out").rglob("*.wav"))
    print("output wav count:", len(out_files))

    # 整组一起拖（应只产生一条）
    result2 = service.add_tasks([str(v) for v in volumes])
    print("add-all:", result2)
    if result2["ids"]:
        service.start()  # 批次结束后已自动暂停
        t2 = wait_done(service, result2["ids"][0])
        print("final all:", t2["state"] if t2 else None, "source=", t2["source"] if t2 else None)
    print("total tasks in snapshot:", len(service.snapshot()["tasks"]))
    runtime.close()


if __name__ == "__main__":
    main()
