from __future__ import annotations

import json
import os
import re
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence

# 8 位优先：RJ0174144212124124 这类「RJ + 正确号 + 尾巴数字」要取前 8 位，
# 不能因为后面还跟着数字就整个放弃（旧规则会返回 None，目录因此不被当成作品）。
_RJ = re.compile(r"[RBV]J(\d{8}|\d{6})", re.IGNORECASE)
_VOLUME_SUFFIX = re.compile(r"(?:\.(?:part)?\d{2,4}|\.z\d{2})$", re.IGNORECASE)


def extract_rj(text: str) -> Optional[str]:
    match = _RJ.search(text or "")
    return match.group(0).upper() if match else None


def archive_stem(name: str) -> str:
    """从文件名/分卷名里取用于密码候选的存档名。"""
    base = Path(name).name
    base = _VOLUME_SUFFIX.sub("", base)
    return base


@dataclass
class PasswordEntry:
    secret: str
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    created_at: datetime = field(default_factory=datetime.now)
    hits: int = 0
    last_hit_at: Optional[datetime] = None
    tags: List[str] = field(default_factory=list)
    note: str = ""
    enabled: bool = True

    def hit(self) -> None:
        self.hits += 1
        self.last_hit_at = datetime.now()

    def to_dict(self) -> Dict:
        return {
            "id": self.id,
            "secret": self.secret,
            "created_at": self.created_at.isoformat(timespec="seconds"),
            "hits": self.hits,
            "last_hit_at": self.last_hit_at.isoformat(timespec="seconds") if self.last_hit_at else None,
            "tags": list(self.tags),
            "note": self.note,
            "enabled": self.enabled,
        }

    @classmethod
    def from_dict(cls, data: Dict) -> "PasswordEntry":
        return cls(
            secret=str(data.get("secret", "")),
            id=str(data.get("id") or uuid.uuid4().hex),
            created_at=_parse_dt(data.get("created_at")) or datetime.now(),
            hits=int(data.get("hits", 0) or 0),
            last_hit_at=_parse_dt(data.get("last_hit_at")),
            tags=[str(t) for t in data.get("tags", [])],
            note=str(data.get("note", "")),
            enabled=bool(data.get("enabled", True)),
        )


@dataclass(frozen=True)
class PasswordCandidate:
    value: str
    source: str  # temp | auto | library
    password_id: Optional[str] = None


def _parse_dt(value) -> Optional[datetime]:
    if not value:
        return None
    if isinstance(value, datetime):
        return value
    try:
        return datetime.fromisoformat(str(value))
    except ValueError:
        return None


def _score(entry: PasswordEntry, now: datetime, decay: float) -> float:
    score = float(entry.hits)
    if entry.last_hit_at:
        days = max(0.0, (now - entry.last_hit_at).total_seconds() / 86400.0)
        score /= 1.0 + days * decay
    return score


class PasswordLibrary:
    """明文密码库；排序沿用命中次数 + 最近命中衰减。"""

    def __init__(self, entries: Optional[Sequence[PasswordEntry]] = None, decay: float = 0.5):
        self.entries: List[PasswordEntry] = list(entries or [])
        self.decay = decay
        # 多 worker 会并发用同一份密码库：hit 计数与增删都要串行。
        self._lock = threading.RLock()

    def ranked(self, enabled_only: bool = True) -> List[PasswordEntry]:
        with self._lock:
            now = datetime.now()
            items = [e for e in self.entries if e.enabled or not enabled_only]
            return sorted(
                items,
                key=lambda e: (
                    _score(e, now, self.decay),
                    e.last_hit_at or datetime.min,
                    e.created_at,
                ),
                reverse=True,
            )

    def find(self, secret: str) -> Optional[PasswordEntry]:
        with self._lock:
            return next((e for e in self.entries if e.secret == secret), None)

    def find_by_id(self, entry_id: str) -> Optional[PasswordEntry]:
        with self._lock:
            return next((e for e in self.entries if e.id == entry_id), None)

    def add(
        self,
        secret: str,
        *,
        tags: Optional[Iterable[str]] = None,
        note: str = "",
        enabled: bool = True,
    ) -> Optional[PasswordEntry]:
        secret = (secret or "").strip()
        if not secret:
            return None
        with self._lock:
            existing = self.find(secret)
            if existing is not None:
                if tags:
                    for tag in tags:
                        if tag not in existing.tags:
                            existing.tags.append(str(tag))
                if note:
                    existing.note = note
                existing.enabled = existing.enabled or enabled
                return existing
            entry = PasswordEntry(
                secret=secret,
                tags=[str(t) for t in (tags or [])],
                note=note,
                enabled=enabled,
            )
            self.entries.append(entry)
            return entry

    def remove(self, secret_or_id: str) -> bool:
        with self._lock:
            before = len(self.entries)
            self.entries = [e for e in self.entries if e.secret != secret_or_id and e.id != secret_or_id]
            return len(self.entries) != before

    def record_hit(self, secret: str) -> bool:
        with self._lock:
            entry = self.find(secret)
            if entry is None:
                return False
            entry.hit()
            return True

    def to_dict(self) -> Dict:
        with self._lock:
            return {
                "version": 1,
                "decay": self.decay,
                "entries": [e.to_dict() for e in self.entries],
            }

    @classmethod
    def from_dict(cls, data: Dict) -> "PasswordLibrary":
        return cls(
            entries=[PasswordEntry.from_dict(item) for item in data.get("entries", [])],
            decay=float(data.get("decay", 0.5)),
        )

    def save(self, path: Path) -> None:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        with open(tmp, "w", encoding="utf-8") as file:
            json.dump(self.to_dict(), file, ensure_ascii=False, indent=2)
        os.replace(tmp, path)

    @classmethod
    def load(cls, path: Path) -> "PasswordLibrary":
        path = Path(path)
        if not path.exists():
            return cls()
        data = json.loads(path.read_text(encoding="utf-8"))
        return cls.from_dict(data)

    @classmethod
    def from_legacy_text(cls, text: str) -> "PasswordLibrary":
        """兼容旧 password.txt：密码[\\t添加日期\\t命中次数\\t最后命中日期]。"""
        library = cls()
        for line in text.splitlines():
            line = line.rstrip("\r\n")
            if not line.strip():
                continue
            parts = line.split("\t")
            secret = parts[0].strip()
            if not secret:
                continue
            entry = library.add(secret)
            if entry is None:
                continue
            if len(parts) > 1:
                entry.created_at = _parse_dt(parts[1]) or entry.created_at
            if len(parts) > 2:
                try:
                    entry.hits = int(parts[2])
                except ValueError:
                    pass
            if len(parts) > 3:
                entry.last_hit_at = _parse_dt(parts[3])
        return library


class TemporaryPasswordStore:
    """全局临时密码数组：新的在前，对所有待解压任务生效。"""

    def __init__(self, values: Optional[Iterable[str]] = None):
        self._items: List[str] = []
        self._lock = threading.RLock()
        if values:
            self.add_many(values)

    @property
    def items(self) -> List[str]:
        with self._lock:
            return list(self._items)

    def add(self, value: str) -> bool:
        return self.add_many([value]) > 0

    def add_many(self, values: Iterable[str]) -> int:
        with self._lock:
            incoming: List[str] = []
            seen = set(self._items)
            for value in values:
                value = (value or "").strip()
                if not value or value in seen:
                    continue
                seen.add(value)
                incoming.append(value)
            if not incoming:
                return 0
            # 输入顺序即尝试顺序：第一行最先
            self._items = incoming + self._items
            return len(incoming)

    def remove(self, value: str) -> bool:
        with self._lock:
            if value in self._items:
                self._items.remove(value)
                return True
            return False

    def clear(self) -> None:
        with self._lock:
            self._items.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._items)


class PasswordContext:
    """候选生成：临时数组 → 自动候选 → 密码库，候选每次现算。"""

    def __init__(
        self,
        temp: Optional[TemporaryPasswordStore] = None,
        library: Optional[PasswordLibrary] = None,
    ):
        self.temp = temp if temp is not None else TemporaryPasswordStore()
        self.library = library if library is not None else PasswordLibrary()

    def candidates(
        self,
        *,
        archive_name: str,
        task_name: str = "",
        parent_name: str = "",
        inner_names: Sequence[str] = (),
    ) -> List[PasswordCandidate]:
        result: List[PasswordCandidate] = []
        seen = set()

        def add(value: Optional[str], source: str, password_id: Optional[str] = None) -> None:
            value = (value or "").strip()
            if not value or value in seen:
                return
            seen.add(value)
            result.append(PasswordCandidate(value=value, source=source, password_id=password_id))

        for value in self.temp.items:
            add(value, "temp")

        for value in (
            extract_rj(task_name),
            extract_rj(parent_name),
        ):
            add(value, "auto")

        inner_rjs = {rj for rj in (extract_rj(name) for name in inner_names) if rj}
        if len(inner_rjs) == 1:
            add(next(iter(inner_rjs)), "auto")

        add(extract_rj(archive_name), "auto")
        add(archive_stem(archive_name), "auto")

        for entry in self.library.ranked(enabled_only=True):
            add(entry.secret, "library", entry.id)

        return result

    def record_success(self, candidate: PasswordCandidate) -> None:
        if candidate.source == "library":
            self.library.record_hit(candidate.value)
        # 临时/自动候选不自动入库；由 UI 的“保存到密码库”决定
