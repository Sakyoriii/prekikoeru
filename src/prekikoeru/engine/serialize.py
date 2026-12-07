"""把领域对象转成给 Web 的普通字典。

字段名用驼峰，因为前端是 TypeScript；转换只在这一处发生，
别的模块不要直接 json.dumps 领域对象。
"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from prekikoeru.core.config import AppConfig
from prekikoeru.core.scan import archive_disk_size
from prekikoeru.core.tasks import Task, TaskStatus

RJ_RE = re.compile(r"RJ\d{6,8}", re.IGNORECASE)

# 顶层的「显示状态」：done/skipped/cancelled 之外，子包失败会向上传染
_GOOD = {TaskStatus.DONE.value, TaskStatus.SKIPPED.value}


def rj_of(task: Task) -> Optional[str]:
    if task.rj_override:
        return task.rj_override
    match = RJ_RE.search(task.name or task.source.name)
    return match.group(0).upper() if match else None


def _iso(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat(timespec="seconds") if value else None


def _path(value: Optional[Path]) -> Optional[str]:
    return str(value) if value else None


def task_dict(task: Task) -> Dict[str, Any]:
    archive = task.archive
    size_bytes = (
        int(archive.total_size)
        if (archive is not None and archive.total_size > 0)
        else int(task.source_size or 0)
    )
    if size_bytes <= 0 and task.source is not None:
        disk_size = archive_disk_size(task.source)
        if disk_size > 0:
            task.source_size = disk_size
            size_bytes = disk_size
    return {
        "id": task.id,
        "parentId": task.parent_id,
        "name": task.name,
        "rj": rj_of(task),
        "rjOverride": task.rj_override,
        "rjCandidates": list(task.rj_candidates),
        "hasRj": bool(task.rj_override or RJ_RE.search(task.name or task.source.name)),
        "state": task.status.value,
        "stage": task.stage.value if task.stage else None,
        "progress": round(float(task.progress) * 100, 1),
        "currentFile": task.current_file,
        "speedBps": int(task.speed_bps),
        "source": _path(task.source),
        "outputRoot": _path(task.output_root),
        "sizeBytes": size_bytes,
        "volumeCount": archive.volume_count if archive else None,
        "isSplit": bool(archive.is_split) if archive else False,
        "encrypted": bool(archive.header_encrypted) if archive else False,
        "attempts": task.attempts,
        "startedAt": _iso(task.started_at),
        "finishedAt": _iso(task.finished_at),
        "elapsedMs": int(task.elapsed_ms),
        "error": (
            {
                "code": task.error.code,
                "message": task.error.message,
                "stage": task.error.stage.value if task.error.stage else None,
                "detail": task.error.detail,
            }
            if task.error
            else None
        ),
        "operations": list(task.operations),
        "createdAt": _iso(task.created_at),
        "updatedAt": _iso(task.updated_at),
    }


def counts_of(tasks: Iterable[Task]) -> Dict[str, int]:
    """按顶层任务计数，但状态要汇总父任务自身和最坏子包。

    父任务进入 NEEDS_ATTENTION/FAILED 后不应被子包的 done 覆盖；这与前端
    rollup 的语义保持一致。
    """
    items = list(tasks)
    by_id = {task.id: task for task in items}
    children: Dict[str, List[Task]] = {}
    for task in items:
        if task.parent_id:
            children.setdefault(task.parent_id, []).append(task)

    severity = {
        TaskStatus.FAILED: 6,
        TaskStatus.NEEDS_PASSWORD: 5,
        TaskStatus.NEEDS_ATTENTION: 4,
        TaskStatus.INTERRUPTED: 4,
        TaskStatus.EXTRACTING: 3,
        TaskStatus.UNNESTING: 3,
        TaskStatus.INSERT_RJ: 3,
        TaskStatus.FILTERING: 3,
        TaskStatus.SCANNING: 3,
        TaskStatus.RENAMING: 3,
        TaskStatus.QUEUED: 2,
        TaskStatus.SKIPPED: 1,
        TaskStatus.CANCELLED: 1,
        TaskStatus.DONE: 0,
    }
    cache: Dict[str, TaskStatus] = {}

    def rollup(task: Task, seen: Optional[set] = None) -> TaskStatus:
        if task.id in cache:
            return cache[task.id]
        seen = set(seen or ())
        if task.id in seen:
            return task.status
        seen.add(task.id)
        worst = task.status
        for child in children.get(task.id, ()):
            child_state = rollup(child, seen)
            if severity.get(child_state, 3) > severity.get(worst, 3):
                worst = child_state
        cache[task.id] = worst
        return worst

    tops = [t for t in items if not t.parent_id or t.parent_id not in by_id]
    result = {"total": len(tops), "done": 0, "failed": 0, "needsPassword": 0,
              "needsAttention": 0, "running": 0, "queued": 0, "skipped": 0}
    for task in tops:
        state = rollup(task).value
        if state == TaskStatus.DONE.value:
            result["done"] += 1
        elif state == TaskStatus.FAILED.value:
            result["failed"] += 1
        elif state == TaskStatus.NEEDS_PASSWORD.value:
            result["needsPassword"] += 1
        elif state in (TaskStatus.NEEDS_ATTENTION.value, TaskStatus.INTERRUPTED.value):
            result["needsAttention"] += 1
        elif state in (TaskStatus.SKIPPED.value, TaskStatus.CANCELLED.value):
            result["skipped"] += 1
        elif state == TaskStatus.QUEUED.value:
            result["queued"] += 1
        else:
            result["running"] += 1
    return result


def _rule_dict(rule: Any) -> Dict[str, Any]:
    return {"enabled": rule.enabled, "pattern": rule.pattern, "description": rule.description}


def settings_dict(config: AppConfig) -> Dict[str, Any]:
    paths = config.paths
    extraction = config.extraction
    thresholds = extraction.thresholds
    timeout = extraction.timeout
    stego = extraction.stego
    filters = config.filters
    meta = config.metadata
    rename = config.renaming
    ui = config.ui
    return {
        "output": paths.output,
        "recycle": paths.recycle,
        "deletionMode": config.deletion.mode,
        "afterExtract": config.deletion.after_extract,
        "afterInner": config.deletion.after_inner,
        "sevenzip": extraction.sevenzip_path,
        "parallel": extraction.max_parallel,
        "strategy": extraction.strategy,
        "encoding": extraction.encoding,
        # V2.1：任务并发/全局 7z 许可/分类策略（taskWorkers、globalLimit 重启生效）
        "taskWorkers": extraction.task_workers,
        "globalLimit": extraction.global_7z_limit,
        "parallelEncrypted": extraction.parallel_encrypted,
        "classification": extraction.classification.enabled,
        "mtExclusive": extraction.classification.mt_exclusive,
        "stParallel": extraction.classification.st_parallel,
        "ioParallel": extraction.classification.io_parallel,
        "mmtMt": extraction.classification.mmt_mt,
        "mmtSt": extraction.classification.mmt_st,
        "probeTimeout": timeout.probe_seconds,
        "noOutputTimeout": timeout.no_output_seconds,
        "avgFileMb": thresholds.avg_file_mb,
        "ratio": thresholds.compression_ratio,
        "forceParallelMb": thresholds.force_parallel_mb,
        "stego": stego.enabled,
        "stegoExt": list(stego.extensions),
        "filterDirs": filters.filter_dirs,
        "filterMatch": filters.match,
        "preRules": [_rule_dict(r) for r in filters.pre],
        "postRules": [_rule_dict(r) for r in filters.post],
        "template": rename.template,
        "dateFormat": rename.date_format,
        "delimiter": rename.delimiter,
        "cvLeft": rename.cv_left,
        "cvRight": rename.cv_right,
        "excludeBracketed": rename.exclude_bracketed,
        "fullwidth": rename.fullwidth_illegal,
        "makeIcon": rename.make_icon,
        "removeJpg": rename.remove_jpg,
        "tagsMax": rename.tags_max,
        "tagsOrder": list(rename.tags_order),
        "scanDepth": rename.scan_depth,
        "separateForeignInner": rename.separate_foreign_inner,
        "titleOrder": list(rename.title_language_order),
        "rjOrder": list(rename.rjcode_language_order),
        "locale": meta.locale,
        "proxy": meta.proxy,
        "connectTimeout": meta.connect_timeout,
        "readTimeout": meta.read_timeout,
        "sleepInterval": meta.sleep_interval,
        "retry": meta.retry,
        "cacheTtl": meta.cache_ttl_days,
        "blacklist": list(config.blacklist),
        "theme": ui.theme,
        "logLevel": ui.log_level,
        "autoNext": ui.auto_next,
    }
