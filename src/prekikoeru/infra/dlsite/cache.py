from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Optional

_SCHEMA = """
CREATE TABLE IF NOT EXISTS dlsite_cache (
    workno TEXT NOT NULL,
    locale TEXT NOT NULL,
    payload TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    PRIMARY KEY (workno, locale)
);
CREATE INDEX IF NOT EXISTS idx_dlsite_expires ON dlsite_cache(expires_at);
"""


class MetadataCache:
    """DLsite product.json 的 SQLite 缓存；键为 (workno, locale)。"""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript(_SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def get(
        self,
        workno: str,
        locale: str,
        *,
        now: Optional[datetime] = None,
    ) -> Optional[Dict[str, Any]]:
        key = (workno or "").upper(), locale or ""
        now = now or datetime.now()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload, expires_at FROM dlsite_cache WHERE workno = ? AND locale = ?",
                key,
            ).fetchone()
        if row is None:
            return None
        try:
            expires = datetime.fromisoformat(row["expires_at"])
        except ValueError:
            return None
        if expires <= now:
            return None
        try:
            payload = json.loads(row["payload"])
        except (TypeError, ValueError):
            return None
        return payload if isinstance(payload, dict) else None

    def put(
        self,
        workno: str,
        locale: str,
        payload: Dict[str, Any],
        *,
        ttl_days: int = 30,
        now: Optional[datetime] = None,
    ) -> None:
        now = now or datetime.now()
        expires = now + timedelta(days=max(0, int(ttl_days)))
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO dlsite_cache (workno, locale, payload, fetched_at, expires_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(workno, locale) DO UPDATE SET
                    payload=excluded.payload,
                    fetched_at=excluded.fetched_at,
                    expires_at=excluded.expires_at
                """,
                (
                    (workno or "").upper(),
                    locale or "",
                    json.dumps(payload, ensure_ascii=False),
                    now.isoformat(timespec="seconds"),
                    expires.isoformat(timespec="seconds"),
                ),
            )

    def clear(self) -> int:
        with self._connect() as conn:
            cursor = conn.execute("DELETE FROM dlsite_cache")
        return cursor.rowcount

    def purge_expired(self, *, now: Optional[datetime] = None) -> int:
        now = now or datetime.now()
        with self._connect() as conn:
            cursor = conn.execute(
                "DELETE FROM dlsite_cache WHERE expires_at <= ?",
                (now.isoformat(timespec="seconds"),),
            )
        return cursor.rowcount
