"""保存非法设置后，下一次启动是否直接失败（配置文件不可用）。"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(r"H:\dsh_workspace\prekikoeru-next-v2")
sys.path.insert(0, str(ROOT / "src"))

from prekikoeru.app.runtime import Runtime  # noqa: E402
from prekikoeru.core.config import validate_config  # noqa: E402
from prekikoeru.engine.service import EngineService  # noqa: E402

BASE = Path(r"H:\dsh_workspace\prekikoeru-next-v2\tests\manual\run\restart")
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass


def fresh(name):
    path = BASE / name
    if path.exists():
        shutil.rmtree(path)
    path.mkdir(parents=True)
    return path


def attempt(name, patch):
    root = fresh(name)
    runtime = Runtime.create(root=root, need_sevenzip=False, detect_interrupted=False)
    service = EngineService(runtime)
    try:
        service.save_settings(patch)
        saved = True
    except Exception as err:  # noqa: BLE001
        saved = False
        print(name, "save rejected:", err)
    print(name, "saved:", saved, "validate errors:", validate_config(runtime.config))
    runtime.close()
    try:
        Runtime.create(root=root, need_sevenzip=False, detect_interrupted=False)
        print(name, "restart: OK")
    except Exception as err:  # noqa: BLE001
        print(name, "restart: FAILED ->", type(err).__name__, err)


if __name__ == "__main__":
    BASE.mkdir(parents=True, exist_ok=True)
    attempt("template", {"template": "{work_name}"})
    attempt("empty_output", {"output": ""})
    attempt("empty_recycle", {"recycle": ""})
