"""V2.1 真实 7z 矩阵：分类 / -mmt / MT 独占 / 全局许可 + 可选 A/B。

需要真实 7z 子进程；DSH 默认沙箱会拒绝 spawn，请用 danger-full-access 运行。
用法：
    python scripts/v21_real_matrix.py --root H:/dsh_workspace/_progtest/v21matrix
    python scripts/v21_real_matrix.py --root ... --bench
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from prekikoeru.app.classification import ArchiveClass, classify  # noqa: E402
from prekikoeru.app.runtime import Runtime  # noqa: E402
from prekikoeru.core.config import default_config, save_config  # noqa: E402
from prekikoeru.core.tasks import TaskStatus  # noqa: E402
from prekikoeru.infra.sevenzip.locator import find_7z  # noqa: E402


def run_7z(exe: Path, args, *, cwd: Path = None) -> None:
    result = subprocess.run(
        [str(exe), *args],
        cwd=str(cwd) if cwd is not None else None,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode not in (0, 1):
        raise RuntimeError(f"7z 失败 {result.returncode}: {result.stderr[-2000:]}")


def make_payload(folder: Path, count: int = 3, size: int = 4_000_000) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for index in range(count):
        (folder / f"track{index}.bin").write_bytes(os.urandom(size))


def build_fixtures(base: Path, exe: Path) -> dict:
    fixtures = base / "fixtures"
    if fixtures.exists():
        shutil.rmtree(fixtures)
    fixtures.mkdir(parents=True)
    src = fixtures / "_src"
    make_payload(src / "mt", 3)
    make_payload(src / "st", 3)
    make_payload(src / "io", 2)
    make_payload(src / "zip", 3)

    run_7z(exe, ["a", "-ms=off", str(fixtures / "mt.7z"), "mt"], cwd=src)
    run_7z(exe, ["a", "-ms=on", str(fixtures / "stsolid.7z"), "st"], cwd=src)
    run_7z(exe, ["a", "-mx=0", str(fixtures / "io.7z"), "io"], cwd=src)
    with zipfile.ZipFile(fixtures / "plain.zip", "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted((src / "zip").iterdir()):
            archive.write(path, path.name)
    # 第二份 MT 用于验证「两个 MT 同时提交时仍只跑一个 7z」
    shutil.copy2(fixtures / "mt.7z", fixtures / "mt2.7z")
    return {
        "mt": fixtures / "mt.7z",
        "mt2": fixtures / "mt2.7z",
        "stsolid": fixtures / "stsolid.7z",
        "io": fixtures / "io.7z",
        "zip": fixtures / "plain.zip",
    }


class SevenZipSpy:
    """记录每个归档的 -mmt 与同时在跑的 7z 峰值。"""

    def __init__(self, sevenzip):
        self.sevenzip = sevenzip
        self.original = sevenzip.extract
        self.lock = threading.Lock()
        self.active = 0
        self.peak = 0
        self.calls = []
        sevenzip.extract = self._spy

    def _spy(self, archive, dest, **kwargs):
        with self.lock:
            self.active += 1
            self.peak = max(self.peak, self.active)
            self.calls.append((Path(archive).name, kwargs.get("mmt", "absent")))
        try:
            return self.original(archive, dest, **kwargs)
        finally:
            with self.lock:
                self.active -= 1

    def reset(self) -> None:
        with self.lock:
            self.active = 0
            self.peak = 0
            self.calls = []

    def mmt_for(self, archive_name: str):
        return {mmt for name, mmt in self.calls if name == archive_name}


def build_runtime(
    base: Path,
    name: str,
    max_workers=None,
    *,
    conservative: bool = False,
) -> Runtime:
    data = base / f"home-{name}"
    output = base / f"out-{name}"
    recycle = base / f"recycle-{name}"
    config_path = base / f"config-{name}.yaml"
    config = default_config()
    config.paths.output = str(output)
    config.paths.recycle = str(recycle)
    config.deletion.mode = "keep"
    config.filters.pre = []
    config.filters.post = []
    config.renaming.make_icon = False
    if conservative:
        config.extraction.classification.mmt_st = "1"
        config.extraction.classification.io_parallel = 1
    save_config(config, config_path)
    return Runtime.create(
        root=data,
        config_path=config_path,
        need_sevenzip=True,
        max_workers=max_workers,
    )


def classify_operation(task):
    for operation in task.operations:
        if operation.get("op") == "classify":
            return operation
    return None


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=ROOT / ".." / "_progtest" / "v21matrix")
    parser.add_argument("--bench", action="store_true", help="额外跑 N=1 / N=2 批次 A/B")
    args = parser.parse_args()

    base = args.root.resolve()
    if base.exists():
        shutil.rmtree(base)
    base.mkdir(parents=True)
    install = find_7z()
    if install is None:
        print("找不到 7z.exe", file=sys.stderr)
        return 2
    print(f"7z: {install.path} {install.version}")
    fixtures = build_fixtures(base, install.path)

    # 1) 纯分类检查
    runtime = build_runtime(base, "classify")
    checks = []
    try:
        for name in ("mt", "stsolid", "io", "zip"):
            prepared = runtime.sevenzip.prepare(fixtures[name])
            classification = classify(prepared.info)
            prepared.close()
            checks.append((name, classification.kind, classification.method, classification.blocks))
            print(
                f"  classify {name:8s} -> {classification.label:14s} "
                f"method={classification.method!r} blocks={classification.blocks}"
            )
    finally:
        runtime.close()

    expected = {
        "mt": ArchiveClass.MT,
        "stsolid": ArchiveClass.ST_SOLID,
        "io": ArchiveClass.IO,
        "zip": ArchiveClass.ST_NON_SOLID,
    }
    failures = []
    for name, kind, _method, _blocks in checks:
        if kind is not expected[name]:
            failures.append(f"{name} 分类应为 {expected[name].value}，实际 {kind.value}")

    # 2) 四类包同时跑：mmt 策略 + 全局峰值
    runtime = build_runtime(base, "mixed")
    spy = SevenZipSpy(runtime.sevenzip)
    tasks = {}
    failures_local = []
    try:
        manager = runtime.manager
        for name in ("mt", "stsolid", "io", "zip"):
            tasks[name] = manager.submit(fixtures[name], force=True)
        manager.start()
        if not manager.wait_idle(timeout=180):
            failures.append("mixed 批次超时")
        for name, task in tasks.items():
            if task.status is not TaskStatus.DONE:
                failures_local.append(f"{name} 未完成：{task.status.value} {task.error}")
            operation = classify_operation(task)
            if operation is None:
                failures_local.append(f"{name} 没有 classify operation")
            elif operation.get("class") != expected[name].value:
                failures_local.append(
                    f"{name} operation 分类为 {operation.get('class')}，应为 {expected[name].value}"
                )
            mmt_values = spy.mmt_for(fixtures[name].name)
            if mmt_values != {"absent"}:
                failures_local.append(f"{name} 的 -mmt 默认应为缺省，实际 {mmt_values}")
        print(f"  mixed peak 7z = {spy.peak}（上限 6），calls={len(spy.calls)}")
        if spy.peak > 6:
            failures_local.append(f"全局 7z 峰值 {spy.peak} 超过 6")
    finally:
        runtime.close()
    failures.extend(failures_local)

    # 3) 两个 MT 同批：独占门保证同时只有一个 7z
    runtime = build_runtime(base, "mt-exclusive")
    spy = SevenZipSpy(runtime.sevenzip)
    try:
        manager = runtime.manager
        first = manager.submit(fixtures["mt"], force=True)
        second = manager.submit(fixtures["mt2"], force=True)
        manager.start()
        if not manager.wait_idle(timeout=180):
            failures.append("MT 独占批次超时")
        print(f"  MT exclusive peak 7z = {spy.peak}")
        if spy.peak != 1:
            failures.append(f"MT 独占峰值应为 1，实际 {spy.peak}")
        for task in (first, second):
            if task.status is not TaskStatus.DONE:
                failures.append(f"MT 独占任务未完成：{task.status.value}")
    finally:
        runtime.close()

    # 3.5) 保守预设：mmt_st="1" 时 ST/IO 都应真正传 -mmt=1
    runtime = build_runtime(base, "conservative", conservative=True)
    spy = SevenZipSpy(runtime.sevenzip)
    try:
        manager = runtime.manager
        submitted = [
            manager.submit(fixtures[name], force=True)
            for name in ("stsolid", "io", "zip")
        ]
        manager.start()
        if not manager.wait_idle(timeout=180):
            failures.append("保守预设批次超时")
        for name in ("stsolid", "io", "zip"):
            values = spy.mmt_for(fixtures[name].name)
            if values != {1}:
                failures.append(f"保守预设 {name} 的 -mmt 应为 1，实际 {values}")
        print("  保守预设 -mmt=1 检查完成")
    finally:
        runtime.close()

    # 4) 可选 A/B：N=1 vs N=2（同一批 ST-solid 包）
    if args.bench:
        bench_sources = []
        bench_dir = base / "fixtures" / "bench"
        bench_dir.mkdir(exist_ok=True)
        for index in range(4):
            target = bench_dir / f"batch{index}.7z"
            shutil.copy2(fixtures["stsolid"], target)
            bench_sources.append(target)
        results = {}
        for workers in (1, 2):
            runtime = build_runtime(base, f"bench{workers}", max_workers=workers)
            spy = SevenZipSpy(runtime.sevenzip)
            try:
                manager = runtime.manager
                started = time.monotonic()
                submitted = [manager.submit(path, force=True) for path in bench_sources]
                manager.start()
                manager.wait_idle(timeout=300)
                elapsed = time.monotonic() - started
                done = sum(1 for task in submitted if task.status is TaskStatus.DONE)
                results[workers] = (elapsed, done)
                print(
                    f"  A/B N={workers}: {elapsed:.3f}s, done={done}/{len(submitted)}, "
                    f"peak 7z={spy.peak}"
                )
            finally:
                runtime.close()
        if results.get(1) and results.get(2):
            speedup = results[1][0] / max(0.001, results[2][0])
            print(f"  A/B speedup(N=2 vs N=1) = {speedup:.2f}x")

    print()
    if failures:
        for failure in failures:
            print(f"  FAIL {failure}", file=sys.stderr)
        print(f"失败 {len(failures)} 项", file=sys.stderr)
        return 1
    print("V2.1 真实 7z 矩阵检查通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
