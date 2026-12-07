from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Iterable, List, Optional, Sequence

from prekikoeru.core.tasks import Stage, Task, TaskError, TaskStatus

_SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    parent_id TEXT,
    name TEXT NOT NULL,
    status TEXT NOT NULL,
    stage TEXT,
    output_root TEXT,
    merge_into TEXT,
    source_size INTEGER NOT NULL DEFAULT 0,
    password TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    error_code TEXT,
    error_message TEXT,
    error_stage TEXT,
    error_detail TEXT,
    rj_override TEXT,
    rj_candidates TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);
CREATE TABLE IF NOT EXISTS processed (
    path TEXT PRIMARY KEY,
    size INTEGER NOT NULL,
    mtime REAL NOT NULL,
    first_seen TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS temp_passwords (
    batch_id TEXT NOT NULL,
    position INTEGER NOT NULL,
    value TEXT NOT NULL,
    PRIMARY KEY (batch_id, value)
);
"""


_MIGRATIONS = (
    ("started_at", "ALTER TABLE tasks ADD COLUMN started_at TEXT"),
    ("finished_at", "ALTER TABLE tasks ADD COLUMN finished_at TEXT"),
    ("rj_override", "ALTER TABLE tasks ADD COLUMN rj_override TEXT"),
    ("rj_candidates", "ALTER TABLE tasks ADD COLUMN rj_candidates TEXT"),
    ("merge_into", "ALTER TABLE tasks ADD COLUMN merge_into TEXT"),
    ("source_size", "ALTER TABLE tasks ADD COLUMN source_size INTEGER NOT NULL DEFAULT 0"),
)


class TaskStore:
    """SQLite 状态库；每次操作独立连接，避免跨线程共享 connection。"""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._session() as conn:
            conn.executescript(_SCHEMA)
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(tasks)")}
            for name, ddl in _MIGRATIONS:
                if name not in columns:
                    conn.execute(ddl)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=30000")
        return conn

    @contextmanager
    def _session(self):
        """一次操作一个连接：with 只负责提交/回滚，这里负责真正 close。

        `with sqlite3.connect(...)` 不会关闭连接，多 worker 并发写时句柄会堆积。
        """
        conn = self._connect()
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def upsert_task(self, task: Task) -> None:
        error = task.error
        with self._session() as conn:
            conn.execute(
                """
                INSERT INTO tasks (
                    id, source, parent_id, name, status, stage, output_root,
                    merge_into, source_size,
                    password, attempts, error_code, error_message, error_stage,
                    error_detail, rj_override, rj_candidates,
                    created_at, updated_at, started_at, finished_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    source=excluded.source, parent_id=excluded.parent_id,
                    name=excluded.name, status=excluded.status, stage=excluded.stage,
                    output_root=excluded.output_root, merge_into=excluded.merge_into,
                    source_size=excluded.source_size, password=excluded.password,
                    attempts=excluded.attempts, error_code=excluded.error_code,
                    error_message=excluded.error_message, error_stage=excluded.error_stage,
                    error_detail=excluded.error_detail, rj_override=excluded.rj_override,
                    rj_candidates=excluded.rj_candidates, updated_at=excluded.updated_at,
                    started_at=excluded.started_at, finished_at=excluded.finished_at
                """,
                (
                    task.id,
                    str(task.source),
                    task.parent_id,
                    task.name,
                    task.status.value,
                    task.stage.value if task.stage else None,
                    str(task.output_root) if task.output_root else None,
                    str(task.merge_into) if task.merge_into else None,
                    int(task.source_size or 0),
                    task.password,
                    task.attempts,
                    error.code if error else None,
                    error.message if error else None,
                    error.stage.value if error and error.stage else None,
                    error.detail if error else None,
                    task.rj_override,
                    json.dumps(task.rj_candidates) if task.rj_candidates else None,
                    task.created_at.isoformat(timespec="seconds"),
                    task.updated_at.isoformat(timespec="seconds"),
                    task.started_at.isoformat(timespec="seconds") if task.started_at else None,
                    task.finished_at.isoformat(timespec="seconds") if task.finished_at else None,
                ),
            )

    def get_task(self, task_id: str) -> Optional[Task]:
        with self._session() as conn:
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return self._row_to_task(row) if row else None

    def list_tasks(self, status: Optional[TaskStatus] = None) -> List[Task]:
        with self._session() as conn:
            if status is None:
                rows = conn.execute("SELECT * FROM tasks ORDER BY created_at").fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM tasks WHERE status = ? ORDER BY created_at",
                    (status.value,),
                ).fetchall()
        return [self._row_to_task(row) for row in rows]

    def delete_tasks(self, task_ids: Sequence[str]) -> int:
        ids = [task_id for task_id in task_ids if task_id]
        if not ids:
            return 0
        with self._session() as conn:
            removed = 0
            for task_id in ids:
                cur = conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
                removed += cur.rowcount
            conn.commit()
            return removed

    def list_unfinished(self) -> List[Task]:
        with self._session() as conn:
            rows = conn.execute(
                "SELECT * FROM tasks WHERE status NOT IN (?, ?, ?, ?) ORDER BY created_at",
                (TaskStatus.DONE.value, TaskStatus.SKIPPED.value, TaskStatus.FAILED.value, TaskStatus.CANCELLED.value),
            ).fetchall()
        return [self._row_to_task(row) for row in rows]

    def mark_interrupted(self) -> List[Task]:
        """启动时把上次未跑完的任务标为 INTERRUPTED；待密码/需关注保持原状。"""
        running = (
            TaskStatus.QUEUED,
            TaskStatus.PROBING,
            TaskStatus.EXTRACTING,
            TaskStatus.UNNESTING,
            TaskStatus.SCANNING,
            TaskStatus.INSERT_RJ,
            TaskStatus.FILTERING,
            TaskStatus.RENAMING,
        )
        placeholders = ", ".join("?" for _ in running)
        with self._session() as conn:
            rows = conn.execute(
                f"SELECT * FROM tasks WHERE status IN ({placeholders}) ORDER BY created_at",
                tuple(status.value for status in running),
            ).fetchall()
        tasks = [self._row_to_task(row) for row in rows]
        for task in tasks:
            task.status = TaskStatus.INTERRUPTED
            task.error = TaskError(
                code="PK-0003",
                message="上次退出时任务尚未完成",
                stage=task.stage,
            )
            task.touch()
            self.upsert_task(task)
        return tasks

    @staticmethod
    def _row_to_task(row: sqlite3.Row) -> Task:
        error = None
        if row["error_code"]:
            error = TaskError(
                code=row["error_code"],
                message=row["error_message"] or "",
                stage=Stage(row["error_stage"]) if row["error_stage"] else None,
                detail=row["error_detail"],
            )
        return Task(
            id=row["id"],
            source=Path(row["source"]),
            parent_id=row["parent_id"],
            name=row["name"],
            status=TaskStatus(row["status"]),
            stage=Stage(row["stage"]) if row["stage"] else None,
            output_root=Path(row["output_root"]) if row["output_root"] else None,
            merge_into=Path(row["merge_into"]) if row["merge_into"] else None,
            source_size=int(row["source_size"] or 0),
            password=row["password"],
            attempts=row["attempts"],
            rj_override=row["rj_override"],
            rj_candidates=json.loads(row["rj_candidates"]) if row["rj_candidates"] else [],
            error=error,
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
            started_at=datetime.fromisoformat(row["started_at"]) if row["started_at"] else None,
            finished_at=datetime.fromisoformat(row["finished_at"]) if row["finished_at"] else None,
        )

    def mark_processed(self, path: Path, size: int, mtime: float) -> None:
        with self._session() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO processed(path, size, mtime, first_seen) VALUES (?, ?, ?, ?)",
                (str(Path(path).resolve()), int(size), float(mtime), datetime.now().isoformat(timespec="seconds")),
            )

    def is_processed(self, path: Path) -> bool:
        with self._session() as conn:
            row = conn.execute(
                "SELECT 1 FROM processed WHERE path = ?",
                (str(Path(path).resolve()),),
            ).fetchone()
        return row is not None

    def unmark_processed(self, path: Path) -> None:
        with self._session() as conn:
            conn.execute(
                "DELETE FROM processed WHERE path = ?",
                (str(Path(path).resolve()),),
            )

    def save_temp_passwords(self, values: Sequence[str], batch_id: str = "default") -> None:
        with self._session() as conn:
            conn.execute("DELETE FROM temp_passwords WHERE batch_id = ?", (batch_id,))
            conn.executemany(
                "INSERT OR IGNORE INTO temp_passwords(batch_id, position, value) VALUES (?, ?, ?)",
                [(batch_id, index, value) for index, value in enumerate(values)],
            )

    def load_temp_passwords(self, batch_id: str = "default") -> List[str]:
        with self._session() as conn:
            rows = conn.execute(
                "SELECT value FROM temp_passwords WHERE batch_id = ? ORDER BY position",
                (batch_id,),
            ).fetchall()
        return [row["value"] for row in rows]

    def clear_temp_passwords(self, batch_id: str = "default") -> None:
        with self._session() as conn:
            conn.execute("DELETE FROM temp_passwords WHERE batch_id = ?", (batch_id,))


def task_to_json(task: Task) -> str:
    return json.dumps(
        {
            "id": task.id,
            "source": str(task.source),
            "status": task.status.value,
            "stage": task.stage.value if task.stage else None,
        },
        ensure_ascii=False,
    )
