from __future__ import annotations

import argparse
import os
import re
import shutil
import sys
from pathlib import Path
from typing import Iterable, List, Optional

from prekikoeru.app.diagnostics import export_diagnostics
from prekikoeru.app.runtime import Runtime
from prekikoeru.app.task_manager import TaskEvent
from prekikoeru.core.appdirs import app_paths
from prekikoeru.core.config import ConfigError, load_config, save_config, validate_config
from prekikoeru.core.encoding import repair_mojibake_tree
from prekikoeru.core.passwords import PasswordLibrary
from prekikoeru.core.scan import is_archive_candidate
from prekikoeru.core.tasks import TaskStatus
from prekikoeru.infra.dlsite.cache import MetadataCache
from prekikoeru.infra.sevenzip.errors import SevenZipNotFound

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_NEEDS_USER = 2

from prekikoeru.core.scan import expand_inputs, is_volume_continuation  # noqa: E402,F401


def _print_event(event: TaskEvent) -> None:
    name = event.task.name or str(event.task.source)
    message = f" {event.message}" if event.message else ""
    print(f"[{event.kind}] {name}{message}", flush=True)


def _exit_for(tasks: List) -> int:
    statuses = {task.status for task in tasks}
    if statuses & {TaskStatus.FAILED}:
        return EXIT_FAILED
    if statuses & {TaskStatus.NEEDS_PASSWORD, TaskStatus.NEEDS_ATTENTION}:
        return EXIT_NEEDS_USER
    return EXIT_OK


def _add_common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--config", type=Path, default=None, help="配置文件路径")
    parser.add_argument("--root", type=Path, default=None, help="数据目录（默认 %%LOCALAPPDATA%%/prekikoeru）")
    parser.add_argument("--portable", action="store_true", help="把数据目录放在程序/cwd 下的 data/")


def _cmd_extract(args: argparse.Namespace) -> int:
    runtime = Runtime.create(
        root=args.root,
        config_path=args.config,
        portable=args.portable,
        need_sevenzip=True,
        on_event=_print_event,
        max_workers=args.workers,
        global_7z_limit=args.global_limit,
        skip_processed=not args.force,
    )
    try:
        stego = runtime.config.extraction.stego
        sources = expand_inputs(
            args.paths,
            extra_suffixes=stego.extensions if stego.enabled else (),
        )
        if not sources:
            print("没有找到可处理的压缩包", file=sys.stderr)
            return EXIT_FAILED
        if runtime.interrupted:
            print(
                f"warning: 检测到 {len(runtime.interrupted)} 个上次中断的任务；"
                "可用 `prekikoeru resume` 恢复",
                file=sys.stderr,
            )
        if args.password:
            added = runtime.add_passwords(args.password)
            if added:
                print(f"已加入 {added} 个临时密码", flush=True)
        assert runtime.manager is not None
        tasks = [runtime.manager.submit(path, force=args.force) for path in sources]
        print(f"已提交 {len(tasks)} 个任务", flush=True)
        runtime.manager.start()
        runtime.manager.wait_idle()
        done = sum(1 for task in tasks if task.status == TaskStatus.DONE)
        skipped = sum(1 for task in tasks if task.status == TaskStatus.SKIPPED)
        print(f"完成 {done} 个，跳过 {skipped} 个，共 {len(tasks)} 个", flush=True)
        for task in tasks:
            if task.status != TaskStatus.DONE:
                detail = f"：{task.error.message}" if task.error else ""
                print(f"  {task.status.value} {task.name}{detail}", flush=True)
        return _exit_for(tasks)
    finally:
        runtime.close()


def _cmd_resume(args: argparse.Namespace) -> int:
    runtime = Runtime.create(
        root=args.root,
        config_path=args.config,
        portable=args.portable,
        need_sevenzip=True,
        on_event=_print_event,
        max_workers=args.workers,
        global_7z_limit=args.global_limit,
        skip_processed=False,
    )
    try:
        if not runtime.interrupted:
            print("没有需要恢复的中断任务")
            return EXIT_OK
        assert runtime.manager is not None
        tasks = runtime.manager.requeue_interrupted()
        print(f"恢复 {len(tasks)} 个中断任务", flush=True)
        runtime.manager.start()
        runtime.manager.wait_idle()
        for task in tasks:
            detail = f"：{task.error.message}" if task.error else ""
            print(f"  {task.status.value} {task.name}{detail}", flush=True)
        return _exit_for(tasks)
    finally:
        runtime.close()


def _cmd_rename(args: argparse.Namespace) -> int:
    runtime = Runtime.create(
        root=args.root,
        config_path=args.config,
        portable=args.portable,
        need_sevenzip=False,
        detect_interrupted=False,
    )
    failures = 0
    try:
        for raw in args.paths:
            root = Path(raw)
            if not root.is_dir():
                print(f"跳过（不是目录）：{raw}", file=sys.stderr)
                failures += 1
                continue
            outcome = runtime.rename_stage.run(root)
            if not outcome.results:
                print(f"没有发现 RJ 目录：{raw}", flush=True)
            for result in outcome.results:
                if result.status == "failed":
                    failures += 1
                    print(f"  [失败] {result.rjcode} {result.message}", flush=True)
                elif result.status == "renamed":
                    print(f"  [改名] {result.folder.name} -> {result.new_folder.name}", flush=True)
                else:
                    print(f"  [不变] {result.folder.name}", flush=True)
                for warning in result.warnings:
                    print(f"    warning: {warning}", flush=True)
        return EXIT_FAILED if failures else EXIT_OK
    finally:
        runtime.close()


def _cmd_migrate(args: argparse.Namespace) -> int:
    """迁移旧项目 config.yaml / password.txt；按约定不迁移 DLsite cache.db。"""
    source = Path(args.source)
    if not source.is_dir():
        print(f"旧项目目录不存在：{source}", file=sys.stderr)
        return EXIT_FAILED
    paths = app_paths(args.root, portable=args.portable).ensure()
    target_config = Path(args.config) if args.config else paths.config
    messages: List[str] = []

    old_config = source / "config.yaml"
    if old_config.exists():
        try:
            loaded = load_config(old_config)
        except ConfigError as err:
            print(f"旧配置解析失败：{err}", file=sys.stderr)
            return EXIT_FAILED
        errors = validate_config(loaded.config)
        if errors:
            print("旧配置迁移后校验失败：", file=sys.stderr)
            for error in errors:
                print(f"  - {error}", file=sys.stderr)
            return EXIT_FAILED
        if target_config.exists():
            backup = target_config.with_suffix(target_config.suffix + ".bak")
            shutil.copy2(target_config, backup)
            messages.append(f"已备份原配置：{backup}")
        save_config(loaded.config, target_config)
        messages.append(f"配置已迁移：{old_config} -> {target_config}")
        for warning in loaded.warnings:
            messages.append(f"warning: {warning}")
    else:
        messages.append(f"未找到 {old_config}，跳过配置迁移")

    old_passwords = source / "password.txt"
    if old_passwords.exists():
        library = PasswordLibrary.load(paths.passwords)
        imported = PasswordLibrary.from_legacy_text(
            old_passwords.read_text(encoding="utf-8", errors="replace")
        )
        added = 0
        for entry in imported.entries:
            if library.find(entry.secret) is not None:
                continue
            created = library.add(entry.secret, enabled=entry.enabled)
            if created is None:
                continue
            created.hits = entry.hits
            created.created_at = entry.created_at
            created.last_hit_at = entry.last_hit_at
            added += 1
        library.save(paths.passwords)
        messages.append(f"密码已导入 {added} 条（共 {len(imported.entries)} 条）：{paths.passwords}")
    else:
        messages.append(f"未找到 {old_passwords}，跳过密码迁移")

    if (source / "cache.db").exists():
        messages.append("已跳过旧 DLsite cache.db（按约定不迁移）")

    for message in messages:
        print(message)
    return EXIT_OK


def _cmd_fix_encoding(args: argparse.Namespace) -> int:
    """修复已解压目录里 Shift-JIS 被按 GBK 解码的乱码文件名。"""
    failures = 0
    total = 0
    for raw in args.paths:
        root = Path(raw)
        if not root.is_dir():
            print(f"跳过（不是目录）：{raw}", file=sys.stderr)
            failures += 1
            continue
        try:
            changes = repair_mojibake_tree(root, dry_run=args.dry_run)
        except OSError as err:
            print(f"扫描失败：{root}：{err}", file=sys.stderr)
            failures += 1
            continue
        for old, new in changes:
            print(f"  [修复] {old.name} -> {new.name}", flush=True)
        print(f"{root}：{'将修复' if args.dry_run else '已修复'} {len(changes)} 项", flush=True)
        total += len(changes)
    if args.dry_run:
        print("（dry-run，未落盘）")
    else:
        print(f"共修复 {total} 项")
    return EXIT_FAILED if failures else EXIT_OK


def _cmd_config_check(args: argparse.Namespace) -> int:
    paths = app_paths(args.root, portable=args.portable).ensure()
    config_file = Path(args.config) if args.config else paths.config
    try:
        loaded = load_config(config_file)
    except ConfigError as err:
        print(f"配置加载失败：{err}", file=sys.stderr)
        return EXIT_FAILED
    for warning in loaded.warnings:
        print(f"warning: {warning}")
    errors = validate_config(loaded.config)
    if errors:
        for error in errors:
            print(f"error: {error}", file=sys.stderr)
        return EXIT_FAILED
    print(f"配置有效：{config_file}")
    return EXIT_OK


def _cmd_cache_clear(args: argparse.Namespace) -> int:
    paths = app_paths(args.root, portable=args.portable).ensure()
    cache = MetadataCache(paths.cache)
    removed = cache.clear()
    print(f"已清空 DLsite 缓存 {removed} 条：{paths.cache}")
    return EXIT_OK


def _cmd_diagnose(args: argparse.Namespace) -> int:
    runtime = Runtime.create(
        root=args.root,
        config_path=args.config,
        portable=args.portable,
        need_sevenzip=False,
        detect_interrupted=False,
    )
    try:
        target = export_diagnostics(runtime, destination=args.output)
        print(f"诊断包已导出：{target}")
        return EXIT_OK
    finally:
        runtime.close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="prekikoeru", description="Kikoeru 音声库入库前处理")
    subparsers = parser.add_subparsers(dest="command", required=True)

    extract = subparsers.add_parser("extract", help="解压/过滤/重命名一批压缩包")
    extract.add_argument("paths", nargs="+", help="压缩包或包含压缩包的目录")
    extract.add_argument("--force", action="store_true", help="忽略 processed 去重，强制重跑")
    extract.add_argument(
        "--workers", type=int, default=None, help="顶层任务并发（默认取配置 extraction.task_workers，2）"
    )
    extract.add_argument(
        "--global-limit", type=int, default=None, help="全局同时运行的 7z 上限（默认取配置，6）"
    )
    extract.add_argument("--password", action="append", default=[], help="临时密码，可重复")
    _add_common(extract)
    extract.set_defaults(func=_cmd_extract)

    resume = subparsers.add_parser("resume", help="恢复上次中断（INTERRUPTED）的任务")
    resume.add_argument(
        "--workers", type=int, default=None, help="顶层任务并发（默认取配置 extraction.task_workers，2）"
    )
    resume.add_argument(
        "--global-limit", type=int, default=None, help="全局同时运行的 7z 上限（默认取配置，6）"
    )
    _add_common(resume)
    resume.set_defaults(func=_cmd_resume)

    rename = subparsers.add_parser("rename", help="对已解压目录按 DLsite 元数据改名")
    rename.add_argument("paths", nargs="+", help="输出根目录（可多个）")
    _add_common(rename)
    rename.set_defaults(func=_cmd_rename)

    fix_encoding = subparsers.add_parser(
        "fix-encoding", help="修复 Shift-JIS 被按 GBK 解码的乱码文件名"
    )
    fix_encoding.add_argument("paths", nargs="+", help="已解压目录（可多个）")
    fix_encoding.add_argument(
        "--dry-run", action="store_true", help="只列出将修复的项目，不落盘"
    )
    fix_encoding.set_defaults(func=_cmd_fix_encoding)

    config_check = subparsers.add_parser("config-check", help="加载并校验配置")
    _add_common(config_check)
    config_check.set_defaults(func=_cmd_config_check)

    migrate = subparsers.add_parser("migrate", help="迁移旧项目 config.yaml / password.txt（不迁移旧 DLsite 缓存）")
    migrate.add_argument("source", help="旧 prekikoeru 项目目录")
    _add_common(migrate)
    migrate.set_defaults(func=_cmd_migrate)

    cache_clear = subparsers.add_parser("cache-clear", help="清空 DLsite 元数据缓存")
    _add_common(cache_clear)
    cache_clear.set_defaults(func=_cmd_cache_clear)

    diagnose = subparsers.add_parser("diagnose", help="导出诊断包（配置/环境/任务状态/日志）")
    diagnose.add_argument("--output", type=Path, default=None, help="输出 zip 路径")
    _add_common(diagnose)
    diagnose.set_defaults(func=_cmd_diagnose)
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except SevenZipNotFound as err:
        print(str(err), file=sys.stderr)
        return EXIT_FAILED
    except ConfigError as err:
        print(f"配置错误：{err}", file=sys.stderr)
        return EXIT_FAILED
    except FileNotFoundError as err:
        print(str(err), file=sys.stderr)
        return EXIT_FAILED
    except KeyboardInterrupt:
        print("已中断", file=sys.stderr)
        return 130


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
