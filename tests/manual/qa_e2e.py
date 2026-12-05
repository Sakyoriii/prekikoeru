"""真实 7z 端到端（如果沙箱允许子进程）：解压 -> 去套娃 -> 补 RJ -> 过滤 -> 完成。"""

from __future__ import annotations

import shutil
import sys
import time
import zipfile
from pathlib import Path

ROOT = Path(r"H:\dsh_workspace\prekikoeru-next-v2")
sys.path.insert(0, str(ROOT / "src"))

from prekikoeru.app.runtime import Runtime  # noqa: E402
from prekikoeru.core.tasks import TaskStatus  # noqa: E402
from prekikoeru.engine.service import EngineService  # noqa: E402

BASE = Path(r"H:\dsh_workspace\prekikoeru-next-v2\tests\manual\run\e2e")
if BASE.exists():
    shutil.rmtree(BASE)
BASE.mkdir(parents=True)

src = BASE / "RJ01234567_sample.zip"
with zipfile.ZipFile(src, "w", zipfile.ZIP_DEFLATED) as zf:
    zf.writestr("RJ01234567_sample/track01.wav", b"RIFF" + b"\0" * 20000)
    zf.writestr("RJ01234567_sample/track02.wav", b"RIFF" + b"\0" * 20000)
    zf.writestr("RJ01234567_sample/info.txt", "hello")

root = BASE / "data"
runtime = Runtime.create(root=root, need_sevenzip=True, detect_interrupted=False)
runtime.config.paths.output = str(BASE / "out")
runtime.config.deletion.mode = "keep"
runtime.pipeline.output_root = Path(runtime.config.paths.output)
runtime.pipeline.config = runtime.config
service = EngineService(runtime).attach()
print("7z:", runtime.sevenzip.exe if runtime.sevenzip else None)
print("pipeline output_root:", runtime.pipeline.output_root)

service.start()
added = service.add_tasks([str(src)])
print("added:", added)
tid = added["ids"][0]

deadline = time.time() + 40
last = None
while time.time() < deadline:
    snap = service.snapshot()
    task = next((t for t in snap["tasks"] if t["id"] == tid), None)
    if task and task["state"] != last:
        last = task["state"]
        print(f"[{time.strftime('%H:%M:%S')}] state={task['state']} stage={task['stage']} progress={task['progress']} speed={task['speedBps']} err={task['error']}")
    if task and task["state"] in {"done", "failed", "needs_password", "needs_attention", "cancelled"}:
        break
    time.sleep(0.2)

snap = service.snapshot()
task = next(t for t in snap["tasks"] if t["id"] == tid)
print("final:", task["state"], task["error"], "elapsedMs=", task["elapsedMs"], "speedBps=", task["speedBps"])
print("output tree:")
for path in sorted((BASE / "out").rglob("*")):
    print("  ", path.relative_to(BASE / "out"))
print("detail ops:", [op.get("op") for op in service.detail(tid)["operations"]])
runtime.close()
