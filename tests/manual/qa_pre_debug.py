from __future__ import annotations

import shutil
import sys
import time
import zipfile
from pathlib import Path

ROOT = Path(r"H:\dsh_workspace\prekikoeru-next-v2")
sys.path.insert(0, str(ROOT / "src"))

import prekikoeru.app.pipeline as pl  # noqa: E402
from prekikoeru.app.runtime import Runtime  # noqa: E402
from prekikoeru.core.config import FilterRule  # noqa: E402
from prekikoeru.engine.service import EngineService  # noqa: E402

BASE = Path(r"H:\dsh_workspace\prekikoeru-next-v2\tests\manual\run\predebug")
if BASE.exists():
    shutil.rmtree(BASE)
BASE.mkdir(parents=True)
archive = BASE / "RJ01000041_dead.zip"
with zipfile.ZipFile(archive, "w") as zf:
    zf.writestr("dropme.txt", "x")
    zf.writestr("keep.wav", b"RIFF" + b"\0" * 2000)

orig = pl.pre_filter_entries

def wrap(entries, rules, **kw):
    out = orig(entries, rules, **kw)
    print("PRE", [e.path for e in entries], "->", [e.path for e in out], "rules", [(r.pattern, r.enabled) for r in rules])
    return out

pl.pre_filter_entries = wrap

runtime = Runtime.create(root=BASE / "data", need_sevenzip=True, detect_interrupted=False)
runtime.config.paths.output = str(BASE / "out")
runtime.config.paths.recycle = str(BASE / "recycle")
runtime.pipeline.output_root = Path(runtime.config.paths.output)
runtime.config.deletion.mode = "recycle"
runtime.config.deletion.after_extract = False
runtime.config.filters.pre = [FilterRule(enabled=True, pattern="dropme", description="test")]
runtime.config.filters.post = []
orig_extract = runtime.sevenzip.extract

def ex(*a, **kw):
    print("EXTRACT entries", kw.get("entries"))
    return orig_extract(*a, **kw)

runtime.sevenzip.extract = ex
service = EngineService(runtime).attach()
service.start()
tid = service.add_tasks([str(archive)])["ids"][0]
for _ in range(100):
    task = next(t for t in service.snapshot()["tasks"] if t["id"] == tid)
    if task["state"] in {"done", "failed", "needs_attention"}:
        break
    time.sleep(0.1)
print("state", task["state"])
print("out", [p.name for p in (BASE / "out").rglob("*")])
runtime.close()
