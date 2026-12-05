from __future__ import annotations

import json
import os
import platform
import subprocess
import sys
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Optional

import prekikoeru

from prekikoeru.core.appdirs import AppPaths
from prekikoeru.core.config import save_config
from prekikoeru.core.tasks import TaskStatus


def _task_record(task) -> dict:
    return {
        "id": task.id,
        "source": str(task.source),
        "name": task.name,
        "status": task.status.value,
        "stage": task.stage.value if task.stage else None,
        "output_root": str(task.output_root) if task.output_root else None,
        "progress": round(float(task.progress), 3),
        "attempts": task.attempts,
        "error": (
            {
                "code": task.error.code,
                "message": task.error.message,
                "stage": task.error.stage.value if task.error.stage else None,
            }
            if task.error is not None
            else None
        ),
        "created_at": task.created_at.isoformat(timespec="seconds"),
        "updated_at": task.updated_at.isoformat(timespec="seconds"),
    }


def _probe_writable(label: str, path: Path) -> str:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".prekikoeru-write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return f"{label}: 可写（{path}）"
    except OSError as err:
        return f"{label}: 不可写 [{type(err).__name__}: {err}]（{path}）"


def _token_integrity() -> str:
    if os.name != "nt":
        return "非 Windows"
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.windll.kernel32
        advapi32 = ctypes.windll.advapi32
        process = kernel32.OpenProcess(0x1000, False, os.getpid())
        token = wintypes.HANDLE()
        if not advapi32.OpenProcessToken(process, 0x0008, ctypes.byref(token)):
            return "查询失败"
        size = wintypes.DWORD()
        advapi32.GetTokenInformation(token, 25, None, 0, ctypes.byref(size))
        buffer = ctypes.create_string_buffer(size.value)
        if not advapi32.GetTokenInformation(token, 25, buffer, size.value, ctypes.byref(size)):
            return "查询失败"

        class SidAndAttributes(ctypes.Structure):
            _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", wintypes.DWORD)]

        class MandatoryLabel(ctypes.Structure):
            _fields_ = [("Label", SidAndAttributes)]

        sid = ctypes.cast(buffer, ctypes.POINTER(MandatoryLabel)).contents.Label.Sid
        advapi32.GetSidSubAuthorityCount.argtypes = [ctypes.c_void_p]
        advapi32.GetSidSubAuthorityCount.restype = ctypes.POINTER(ctypes.c_ubyte)
        advapi32.GetSidSubAuthority.argtypes = [ctypes.c_void_p, wintypes.DWORD]
        advapi32.GetSidSubAuthority.restype = ctypes.POINTER(wintypes.DWORD)
        count = advapi32.GetSidSubAuthorityCount(ctypes.c_void_p(sid)).contents.value
        rid = advapi32.GetSidSubAuthority(ctypes.c_void_p(sid), count - 1).contents.value
        return {
            0x0000: "Untrusted",
            0x1000: "Low",
            0x2000: "Medium",
            0x3000: "High",
            0x4000: "System",
        }.get(rid, hex(rid))
    except Exception as err:  # noqa: BLE001 - 诊断本身不能崩
        return f"查询失败：{err}"


def collect_environment_report(runtime) -> str:
    """检查数据/AppData/TEMP/输出目录可写性以及子进程能否启动。"""
    appdata = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    output_line = _probe_writable("输出目录", Path(runtime.output_dir))
    lines = [
        f"Python/打包: {sys.executable}",
        f"进程 PID: {os.getpid()}，完整性级别: {_token_integrity()}",
        f"数据目录: {runtime.paths.root}",
        _probe_writable("数据目录", Path(runtime.paths.root)),
        _probe_writable("AppData", appdata / "prekikoeru-probe"),
        _probe_writable("临时目录", Path(tempfile.gettempdir()) / "prekikoeru-probe"),
        output_line,
    ]
    subprocess_ok = False
    try:
        result = subprocess.run(
            ["cmd", "/c", "echo", "ok"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        subprocess_ok = result.returncode == 0
        if subprocess_ok:
            lines.append("子进程: 可启动")
        else:
            lines.append(f"子进程: 启动失败，退出码 {result.returncode}")
    except OSError as err:
        lines.append(f"子进程: 无法启动 [{type(err).__name__}: {err}]")
    lines.append("")
    if "不可写" in output_line:
        lines.append("结论：输出目录不可写，解压会失败；请在上方输出栏或设置里换到可写目录。")
    if not subprocess_ok:
        lines.append("结论：子进程无法启动，7z 解压会失败；请检查安全软件/父进程启动环境。")
    if any("AppData: 不可写" in line for line in lines):
        lines.append("说明：AppData 不可写不影响便携模式，数据仍写在 exe\\data。")
    return "\n".join(lines)


def export_diagnostics(
    runtime,
    *,
    log_text: str = "",
    destination: Optional[Path] = None,
) -> Path:
    """导出诊断包：配置 + 环境 + 任务状态 + 最近 UI 日志；不含密码库/缓存。"""
    paths: AppPaths = runtime.paths
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = Path(destination) if destination is not None else paths.root / f"diagnostics-{stamp}.zip"
    target.parent.mkdir(parents=True, exist_ok=True)

    tasks = runtime.store.list_tasks()
    counts = {}
    for status in TaskStatus:
        count = sum(1 for task in tasks if task.status == status)
        if count:
            counts[status.value] = count
    sevenzip = getattr(runtime, "sevenzip", None)
    limiter = getattr(runtime, "limiter", None)
    gate = getattr(runtime, "gate", None)
    manager = getattr(runtime, "manager", None)
    scheduler = {
        "task_workers": getattr(manager, "max_workers", None),
        "global_7z_limit": getattr(limiter, "limit", None),
        "limiter": limiter.stats() if limiter is not None else None,
        "gate": gate.stats() if gate is not None else None,
    }
    summary = {
        "app_version": prekikoeru.__version__,
        "python": sys.version,
        "platform": platform.platform(),
        "cwd": str(Path.cwd()),
        "data_root": str(paths.root),
        "config_path": str(paths.config),
        "state_path": str(paths.state),
        "output": str(runtime.output_dir),
        "sevenzip": {
            "path": str(sevenzip.exe) if sevenzip is not None else None,
            "version": getattr(sevenzip, "version", None) if sevenzip is not None else None,
        },
        "interrupted_at_startup": len(getattr(runtime, "interrupted", []) or []),
        "task_counts": counts,
        "tasks_total": len(tasks),
        "scheduler": scheduler,
    }
    environment = "\n".join(
        [
            f"app_version={prekikoeru.__version__}",
            f"python={sys.version.replace(chr(10), ' ')}",
            f"platform={platform.platform()}",
            f"cwd={Path.cwd()}",
            f"data_root={paths.root}",
            f"sevenzip={summary['sevenzip']}",
            f"scheduler={scheduler}",
        ]
    )

    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("summary.json", json.dumps(summary, ensure_ascii=False, indent=2))
        archive.writestr("tasks.json", json.dumps([_task_record(task) for task in tasks], ensure_ascii=False, indent=2))
        archive.writestr("environment.txt", environment + "\n")
        config_tmp = target.with_suffix(".config.yaml")
        try:
            save_config(runtime.config, config_tmp)
            archive.write(config_tmp, "config.yaml")
        finally:
            try:
                config_tmp.unlink()
            except OSError:
                pass
        if log_text:
            archive.writestr("ui-log.txt", log_text)
        if paths.logs.exists():
            logs = sorted(paths.logs.glob("**/*.log"))[-5:]
            for log in logs:
                try:
                    archive.write(log, f"logs/{log.name}")
                except OSError:
                    continue
    return target
