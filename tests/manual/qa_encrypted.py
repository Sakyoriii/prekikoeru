"""真实加密包：普通 ZIP 加密 + 头部加密 ZIP（7z 真实调用）。"""

from __future__ import annotations

import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(r"H:\dsh_workspace\prekikoeru-next-v2")
SEVEN = Path(r"C:\Program Files\7-Zip\7z.exe")
sys.path.insert(0, str(ROOT / "src"))

from prekikoeru.app.runtime import Runtime  # noqa: E402
from prekikoeru.engine.service import EngineService  # noqa: E402

BASE = Path(r"H:\dsh_workspace\prekikoeru-next-v2\tests\manual\run\encrypted-real")
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass


def wait(service, ids, timeout=40):
    end = time.time() + timeout
    last = []
    while time.time() < end:
        tasks = service.snapshot()["tasks"]
        last = [(t["name"], t["state"]) for t in tasks]
        if tasks and all(t["state"] in {"done", "failed", "needs_attention", "needs_password"} for t in tasks):
            return tasks
        time.sleep(0.15)
    return last


def build_zip(path: Path, secret: str, *, header: bool):
    src = BASE / ("src-h" if header else "src-n")
    src.mkdir(parents=True, exist_ok=True)
    (src / "a.txt").write_text("hello encrypted", encoding="utf-8")
    if header:
        args = [
            str(SEVEN), "a", "-t7z", "-mhe=on", str(path), str(src / "a.txt"),
            f"-p{secret}", "-y",
        ]
    else:
        args = [
            str(SEVEN), "a", "-tzip", str(path), str(src / "a.txt"),
            f"-p{secret}", "-y",
        ]
    subprocess.run(args, check=True, capture_output=True)


def run_one(name: str, header: bool):
    root = BASE / name
    if root.exists():
        shutil.rmtree(root)
    root.mkdir(parents=True)
    archive = root / ("header.7z" if header else "normal.zip")
    build_zip(archive, "secret-pw", header=header)

    runtime = Runtime.create(root=root / "data", need_sevenzip=True, detect_interrupted=False)
    runtime.config.paths.output = str(root / "out")
    runtime.config.paths.recycle = str(root / "recycle")
    runtime.pipeline.output_root = Path(runtime.config.paths.output)
    runtime.config.deletion.mode = "keep"
    service = EngineService(runtime).attach()
    service.start()
    tid = service.add_tasks([str(archive)])["ids"][0]
    first = wait(service, [tid])
    print(name, "first states:", [(t["name"], t["state"]) for t in first])

    service.apply_temp_passwords(["wrong-pw", "secret-pw"])
    second = wait(service, [tid])
    print(name, "after pw:", [(t["name"], t["state"], t["error"]["code"] if t["error"] else None) for t in second])
    out = root / "out"
    found = [str(p.relative_to(out)) for p in out.rglob("*")] if out.exists() else []
    print(name, "output:", found)
    runtime.close()


def main():
    if BASE.exists():
        shutil.rmtree(BASE)
    BASE.mkdir(parents=True)
    run_one("normal", False)
    run_one("header", True)


if __name__ == "__main__":
    main()
