"""删除父任务时，子包任务是否被一起清掉 / 变成不可见孤儿。"""

from __future__ import annotations

import shutil
import sys
import time
from pathlib import Path

ROOT = Path(r"H:\dsh_workspace\prekikoeru-next-v2")
sys.path.insert(0, str(ROOT / "src"))

from prekikoeru.app.task_manager import TaskManager  # noqa: E402
from prekikoeru.core.tasks import TaskStatus  # noqa: E402
from prekikoeru.engine.service import EngineService  # noqa: E402
from prekikoeru.infra.sqlite.state import TaskStore  # noqa: E402

BASE = Path(r"H:\dsh_workspace\prekikoeru-next-v2\tests\manual\run\orphan")
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass


def main():
    if BASE.exists():
        shutil.rmtree(BASE)
    BASE.mkdir(parents=True)
    store = TaskStore(BASE / "state.db")
    manager = TaskManager(store, lambda task, cancel: None)
    parent_path = BASE / "parent.zip"
    child_path = BASE / "inner.zip"
    parent_path.write_bytes(b"p")
    child_path.write_bytes(b"c")
    parent = manager.submit(parent_path)
    child = manager.submit(child_path, parent_id=parent.id)
    for task in (parent, child):
        task.status = TaskStatus.DONE
        task.progress = 1.0
        store.upsert_task(task)

    class Runtime:
        pass

    runtime = Runtime()
    runtime.manager = manager
    runtime.store = store
    runtime.library = None
    from prekikoeru.core.config import AppConfig

    runtime.config = AppConfig()
    service = EngineService(runtime)
    service._tasks[parent.id] = parent
    service._tasks[child.id] = child

    print("before:", [t["id"] for t in service.snapshot()["tasks"]], "counts:", service.snapshot()["counts"])
    print("remove parent:", service.remove(parent.id))
    snap = service.snapshot()
    print("after snapshot ids:", [t["id"] for t in snap["tasks"]], "parentId:", [t["parentId"] for t in snap["tasks"]])
    print("counts:", snap["counts"])
    print("child still in DB:", store.get_task(child.id) is not None)
    print("child in _tasks:", child.id in service._tasks)


if __name__ == "__main__":
    main()
