"""取消排队任务后立刻重试：同一个队列项会不会被执行两次。"""

from __future__ import annotations

import shutil
import sys
import threading
import time
from pathlib import Path

ROOT = Path(r"H:\dsh_workspace\prekikoeru-next-v2")
sys.path.insert(0, str(ROOT / "src"))

from prekikoeru.app.task_manager import TaskManager  # noqa: E402
from prekikoeru.core.tasks import TaskStatus  # noqa: E402
from prekikoeru.infra.sqlite.state import TaskStore  # noqa: E402

BASE = Path(r"H:\dsh_workspace\prekikoeru-next-v2\tests\manual\run\cancel_retry")
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass


def main():
    if BASE.exists():
        shutil.rmtree(BASE)
    BASE.mkdir(parents=True)
    store = TaskStore(BASE / "state.db")
    calls = []
    lock = threading.Lock()

    def execute(task, cancel):
        with lock:
            calls.append(task.id)
        time.sleep(0.2)

    manager = TaskManager(store, execute)
    manager.pause()
    manager.start()
    archive = BASE / "queued.zip"
    archive.write_bytes(b"zip")
    task = manager.submit(archive)
    time.sleep(0.2)

    print("cancel:", manager.cancel(task.id), "status:", store.get_task(task.id).status)
    print("retry :", manager.retry(task.id), "status:", store.get_task(task.id).status)
    manager.resume()

    deadline = time.time() + 3
    while time.time() < deadline and len(calls) < 2:
        time.sleep(0.05)
    time.sleep(0.8)
    print("execute calls:", len(calls), calls)
    print("final status:", store.get_task(task.id).status)
    manager.shutdown(wait=False)


if __name__ == "__main__":
    main()
