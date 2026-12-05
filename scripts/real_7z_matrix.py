"""真实 7z 矩阵：生成 fixture → 跑 Pipeline → 校验输出。

需要真实 7z 子进程（PIPE），在普通桌面/提权环境运行；DSH 默认沙箱会拒绝。
用法：
    python scripts/real_7z_matrix.py --root H:/dsh_workspace/_progtest/realmatrix
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from prekikoeru.app.runtime import Runtime  # noqa: E402
from prekikoeru.core.config import FilterRule, default_config, save_config  # noqa: E402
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


def build_fixtures(base: Path, exe: Path) -> dict:
    fixtures = base / "fixtures"
    if fixtures.exists():
        shutil.rmtree(fixtures)
    src_root = fixtures / "_src"
    source = src_root / "plain"
    source.mkdir(parents=True)
    (source / "readme.txt").write_text("hello", encoding="utf-8")
    (source / "日本語ファイル.txt").write_text("unicode", encoding="utf-8")
    (source / "track.tmp").write_text("filter me", encoding="utf-8")
    (source / "nested").mkdir()
    (source / "nested" / "deep.txt").write_text("deep", encoding="utf-8")
    (source / ("长" * 50 + ".txt")).write_text("long", encoding="utf-8")

    run_7z(exe, ["a", str(fixtures / "plain.7z"), "plain"], cwd=src_root)
    run_7z(
        exe,
        ["a", "-psecret", "-mhe=on", str(fixtures / "encrypted.7z"), "plain"],
        cwd=src_root,
    )

    (src_root / "big.bin").write_bytes(os.urandom(2_500_000))
    run_7z(exe, ["a", "-v1m", str(fixtures / "multi.7z"), "big.bin"], cwd=src_root)

    inner = fixtures / "inner.zip"
    with zipfile.ZipFile(inner, "w") as archive:
        archive.writestr("inside.txt", "nested")
    outer = fixtures / "outer.zip"
    with zipfile.ZipFile(outer, "w") as archive:
        archive.write(inner, "inner.zip")
    inner.unlink()

    shutil.copy2(fixtures / "multi.7z.001", fixtures / "missing.7z.001")
    return {
        "plain": fixtures / "plain.7z",
        "encrypted": fixtures / "encrypted.7z",
        "multi": fixtures / "multi.7z.001",
        "outer": fixtures / "outer.zip",
        "missing": fixtures / "missing.7z.001",
    }


def find_named(root: Path, name: str):
    return sorted(root.rglob(name)) if root.exists() else []


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=ROOT / ".." / "_progtest" / "realmatrix")
    parser.add_argument("--password", default="secret")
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

    out = base / "out"
    recycle = base / "recycle"
    data = base / "home"
    config_path = base / "config.yaml"
    config = default_config()
    config.paths.output = str(out)
    config.paths.recycle = str(recycle)
    config.deletion.mode = "recycle"
    config.filters.post = [FilterRule(pattern=r"\.tmp$", description="matrix")]
    config.renaming.make_icon = False
    save_config(config, config_path)

    runtime = Runtime.create(root=data, config_path=config_path, need_sevenzip=True)
    runtime.add_passwords([args.password])
    manager = runtime.manager
    tasks = {}
    for name, path in fixtures.items():
        tasks[name] = manager.submit(path, force=True)
    manager.start()
    if not manager.wait_idle(timeout=180):
        print("等待超时", file=sys.stderr)
    runtime.close()

    failures = []

    def require(condition, message):
        print(("  ok   " if condition else "  FAIL ") + message)
        if not condition:
            failures.append(message)

    require(tasks["plain"].status == TaskStatus.DONE, "plain.7z 完成")
    require(bool(find_named(out, "readme.txt")), "plain/readme.txt 存在")
    require(bool(find_named(out, "日本語ファイル.txt")), "Unicode 文件名存在")
    require(bool(find_named(out, "deep.txt")), "嵌套目录文件存在")
    require(bool(find_named(out, "长" * 50 + ".txt")), "长文件名存在")
    require(not find_named(out, "track.tmp"), "track.tmp 已过滤")
    require(bool(find_named(recycle, "track.tmp")), "track.tmp 进回收站")

    require(tasks["encrypted"].status == TaskStatus.DONE, "encrypted.7z 完成（密码命中）")
    require(tasks["encrypted"].password == args.password, "encrypted.7z 密码正确")

    require(tasks["multi"].status == TaskStatus.DONE, "multi.7z.001 分卷完成")
    require(bool(find_named(out, "big.bin")), "分卷 big.bin 存在")

    require(tasks["outer"].status == TaskStatus.DONE, "outer.zip 完成")
    require(bool(find_named(out, "inside.txt")), "内层包 inside.txt 已解出")

    require(tasks["missing"].status == TaskStatus.FAILED, "missing 分卷失败")
    error_code = tasks["missing"].error.code if tasks["missing"].error else None
    require(error_code == "PK-1103", f"missing 错误码 PK-1103（实际 {error_code}）")

    print()
    if failures:
        print(f"失败 {len(failures)} 项", file=sys.stderr)
        return 1
    print("全部真实 7z 矩阵检查通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
