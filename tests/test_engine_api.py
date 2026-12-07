"""HTTP 引擎接口测试：直接挂 TestClient，不启 uvicorn、不碰 Qt。

假 runtime 只提供 EngineService 真正会读的属性/方法；TaskManager 用 FakeManager
替身，submit 返回什么状态完全由测试控制。
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, List, Optional, Sequence

import pytest
import yaml
from fastapi.testclient import TestClient
from starlette.requests import Request

import prekikoeru
from prekikoeru.app.task_manager import TaskEvent
from prekikoeru.core.config import AppConfig
from prekikoeru.core.passwords import PasswordLibrary, TemporaryPasswordStore
from prekikoeru.core.tasks import Task, TaskStatus
from prekikoeru.engine.api import _resume_after, create_app
from prekikoeru.engine.service import EngineService

TOKEN = "test-token"
AUTH = {"X-PK-Token": TOKEN}


class FakeStore:
    def __init__(self) -> None:
        self.tasks: List[Task] = []
        self.cleared_temp = False
        self.saved_temp: List[str] = []

    def list_tasks(self) -> List[Task]:
        return list(self.tasks)

    def clear_temp_passwords(self) -> None:
        self.cleared_temp = True

    def save_temp_passwords(self, values: Sequence[str]) -> None:
        self.saved_temp = list(values)


class FakeManager:
    def __init__(self) -> None:
        self.on_event = None
        self.paused = False
        self.known: List[str] = []
        self.submitted: List[Any] = []
        self.skip_stems: set = set()
        self.requeue_result: List[Task] = []
        self.extra_passwords: Optional[List[str]] = None
        self.requeue_calls = 0

    def submit(self, path: Path, force: bool = False) -> Task:
        path = Path(path)
        task = Task(source=path, id="task-" + path.stem)
        if path.stem in self.skip_stems:
            task.status = TaskStatus.SKIPPED
        self.known.append(task.id)
        self.submitted.append((path.name, force))
        return task

    def submit_many(self, paths, *, force: bool = False) -> List[Task]:
        return [self.submit(path, force=force) for path in paths]

    def retry(self, task_id: str) -> bool:
        return task_id in self.known

    def retry_rename(self, task_id: str, rjcode: str) -> Task:
        if task_id not in self.known:
            raise KeyError(task_id)
        task = Task(source=Path("H:/a/good.zip"), id=task_id)
        task.status = TaskStatus.DONE
        task.progress = 1.0
        return task

    def set_rj(self, task_id: str, rjcode: str) -> Task:
        if task_id not in self.known:
            raise KeyError(task_id)
        task = Task(source=Path("H:/a/good.zip"), id=task_id)
        task.rj_override = rjcode
        return task

    def skip(self, task_id: str) -> bool:
        return task_id in self.known

    def cancel(self, task_id: str) -> bool:
        return task_id in self.known

    def remove_queued(self, ids: Sequence[str]) -> int:
        removed = [ident for ident in ids if ident in self.known]
        for ident in removed:
            self.known.remove(ident)
        return len(removed)

    def pause(self) -> None:
        self.paused = True

    def resume(self) -> None:
        self.paused = False

    def is_paused(self) -> bool:
        return self.paused

    def start(self) -> None:
        self.started = True

    def retry_all(self) -> List[Task]:
        return list(self.requeue_result)

    def requeue_password_failed(self, extra_passwords: Optional[Sequence[str]] = None) -> List[Task]:
        self.requeue_calls += 1
        self.extra_passwords = list(extra_passwords or [])
        return list(self.requeue_result)


def build_runtime(tmp_path: Path, manager: Any) -> SimpleNamespace:
    output_dir = tmp_path / "output"
    output_dir.mkdir(exist_ok=True)
    config_path = tmp_path / "config.yaml"
    runtime = SimpleNamespace(
        config=AppConfig(),
        store=FakeStore(),
        paths=SimpleNamespace(
            root=tmp_path / "data",
            passwords=tmp_path / "passwords.json",
            config=config_path,
            log=None,
        ),
        library=PasswordLibrary(),
        temp_passwords=TemporaryPasswordStore(),
        manager=manager,
        output_dir=output_dir,
        config_path=config_path,
    )

    # EngineService 通过 runtime.add_passwords 写入临时密码（真实 Runtime 会顺手落盘）
    def add_passwords(values: Sequence[str]) -> int:
        added = runtime.temp_passwords.add_many(values)
        if added:
            runtime.store.save_temp_passwords(runtime.temp_passwords.items)
        return added

    runtime.add_passwords = add_passwords
    return runtime


@pytest.fixture
def api(tmp_path: Path):
    manager = FakeManager()
    runtime = build_runtime(tmp_path, manager)
    service = EngineService(runtime)
    app = create_app(service, TOKEN)
    with TestClient(app) as client:
        yield SimpleNamespace(
            client=client,
            service=service,
            runtime=runtime,
            manager=manager,
            store=runtime.store,
            tmp_path=tmp_path,
        )


# ---- token ------------------------------------------------------------
def test_snapshot_requires_token(api):
    assert api.client.get("/api/snapshot").status_code == 401
    assert api.client.get("/api/snapshot", headers={"X-PK-Token": "wrong"}).status_code == 401
    assert api.client.get("/api/snapshot", headers=AUTH).status_code == 200


def test_tasks_requires_token(api):
    body = {"paths": ["H:/a/good.zip"]}
    assert api.client.post("/api/tasks", json=body).status_code == 401
    assert api.client.post("/api/tasks", json=body, headers={"X-PK-Token": "wrong"}).status_code == 401


def test_query_token_is_accepted(api):
    assert api.client.get("/api/snapshot", params={"t": TOKEN}).status_code == 200


def test_health_is_public(api):
    response = api.client.get("/api/health")
    assert response.status_code == 200
    assert response.headers.get("referrer-policy") == "no-referrer"
    body = response.json()
    assert body["ok"] is True
    assert "session" in body
    assert body["session"]["state"] == "idle"


def test_about_reports_version_and_runtime_paths(api):
    assert api.client.get("/api/about").status_code == 401

    exe = Path("C:/Program Files/7-Zip/7z.exe")
    api.runtime.sevenzip = SimpleNamespace(exe=exe, version="24.09")
    body = api.client.get("/api/about", headers=AUTH).json()

    assert body["name"] == "prekikoeru"
    assert body["version"] == prekikoeru.__version__
    assert body["dataDir"] == str(api.runtime.paths.root)
    assert body["configPath"] == str(api.runtime.config_path)
    assert body["sevenZip"] == {"path": str(exe), "version": "24.09"}
    assert body["python"] and body["platform"]


def test_cors_allows_localhost_and_null_but_blocks_external_origin(api):
    for allowed in ("http://127.0.0.1:8765", "http://localhost:5173", "null"):
        resp = api.client.get("/api/health", headers={"Origin": allowed})
        assert resp.headers.get("access-control-allow-origin") == allowed

    blocked = api.client.get("/api/health", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in blocked.headers


def test_snapshot_shape(api):
    body = api.client.get("/api/snapshot", headers=AUTH).json()
    assert set(body) == {"seq", "session", "counts", "tasks", "settings", "output"}
    assert body["counts"]["total"] == 0
    assert body["tasks"] == []
    assert isinstance(body["output"], str) and body["output"]
    assert body["settings"]["parallel"] >= 1


# ---- settings ---------------------------------------------------------
def test_put_settings_updates_config_and_yaml(api):
    target = api.tmp_path / "library"
    api.runtime.pipeline = SimpleNamespace(output_root=api.tmp_path / "old-output")
    response = api.client.put(
        "/api/settings",
        headers=AUTH,
        json={"values": {"parallel": 3, "output": str(target)}},
    )
    assert response.status_code == 200
    settings = response.json()["settings"]
    assert settings["parallel"] == 3
    assert Path(settings["output"]) == target
    assert api.runtime.config.extraction.max_parallel == 3
    # Pipeline 缓存了 output_root，保存后必须同步，否则文件还写旧目录。
    assert api.runtime.pipeline.output_root == target

    assert api.runtime.config_path.exists()
    saved = yaml.safe_load(api.runtime.config_path.read_text(encoding="utf-8"))
    assert saved["extraction"]["max_parallel"] == 3
    assert Path(saved["paths"]["output"]) == target

    snapshot = api.client.get("/api/snapshot", headers=AUTH).json()
    assert snapshot["settings"]["parallel"] == 3


def test_put_settings_rejects_invalid_config_before_saving(api):
    cases = [
        {"template": "{work_name}"},
        {"output": ""},
        {"recycle": ""},
    ]
    for patch in cases:
        response = api.client.put("/api/settings", headers=AUTH, json={"values": patch})
        assert response.status_code == 400, patch
        assert not api.runtime.config_path.exists(), patch


def test_put_settings_rejects_unwritable_or_file_output(api, tmp_path: Path):
    blocker = tmp_path / "iam-a-file"
    blocker.write_text("x", encoding="utf-8")

    response = api.client.put(
        "/api/settings",
        headers=AUTH,
        json={"values": {"output": str(blocker / "out")}},
    )
    assert response.status_code == 400
    assert "不可写" in response.json()["detail"] or "output" in response.json()["detail"]
    assert not api.runtime.config_path.exists()


def test_put_settings_preserves_tags_order_pairs(api):
    response = api.client.put(
        "/api/settings",
        headers=AUTH,
        json={
            "values": {
                "tagsOrder": [["标签2", "替换2"], "标签1", "原标签 => 新标签"],
            }
        },
    )
    assert response.status_code == 200
    assert response.json()["settings"]["tagsOrder"] == [
        ["标签2", "替换2"],
        "标签1",
        ["原标签", "新标签"],
    ]


def test_put_settings_rejects_bad_tags_order_pair(api):
    response = api.client.put(
        "/api/settings",
        headers=AUTH,
        json={"values": {"tagsOrder": [["只有一项"]]}},
    )
    assert response.status_code == 400
    assert "原标签" in response.json()["detail"]
    assert not api.runtime.config_path.exists()


def test_validate_settings_does_not_save(api):
    response = api.client.post(
        "/api/settings/validate",
        headers=AUTH,
        json={"values": {"template": "{work_name}", "parallel": 0}},
    )
    assert response.status_code == 200
    errors = response.json()["errors"]
    assert any("template" in err or "parallel" in err for err in errors)
    assert not api.runtime.config_path.exists()


def test_validate_warns_when_recycle_is_on_another_volume(api, monkeypatch, tmp_path: Path):
    import prekikoeru.engine.service as service_module

    monkeypatch.setattr(service_module, "same_volume", lambda left, right: False)
    response = api.client.post(
        "/api/settings/validate",
        headers=AUTH,
        json={
            "values": {
                "output": str(tmp_path / "out"),
                "recycle": str(tmp_path / "recycle"),
                "deletionMode": "recycle",
            }
        },
    )
    body = response.json()
    assert body["errors"] == []
    assert body["warnings"] and "分区" in body["warnings"][0]


def test_save_settings_returns_cross_volume_warning(api, monkeypatch, tmp_path: Path):
    import prekikoeru.engine.service as service_module

    monkeypatch.setattr(service_module, "same_volume", lambda left, right: False)
    response = api.client.put(
        "/api/settings",
        headers=AUTH,
        json={
            "values": {
                "output": str(tmp_path / "out"),
                "recycle": str(tmp_path / "recycle"),
                "deletionMode": "recycle",
            }
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["warnings"]
    assert api.runtime.config.paths.recycle == str(tmp_path / "recycle")


def test_no_cross_volume_warning_on_same_volume(api, monkeypatch, tmp_path: Path):
    import prekikoeru.engine.service as service_module

    monkeypatch.setattr(service_module, "same_volume", lambda left, right: True)
    response = api.client.post(
        "/api/settings/validate",
        headers=AUTH,
        json={
            "values": {
                "output": str(tmp_path / "out"),
                "recycle": str(tmp_path / "recycle"),
                "deletionMode": "recycle",
            }
        },
    )
    assert response.json()["warnings"] == []


def test_settings_export_import_yaml_roundtrip(api):
    exported = api.client.post(
        "/api/settings/export",
        headers=AUTH,
        json={"values": {"template": "{rjcode} {work_name}"}},
    )
    assert exported.status_code == 200
    text = exported.json()["text"]
    assert "template:" in text
    assert "{rjcode}" in text

    imported = api.client.post(
        "/api/settings/import",
        headers=AUTH,
        json={"text": text},
    )
    assert imported.status_code == 200
    assert imported.json()["settings"]["template"] == "{rjcode} {work_name}"


def test_put_settings_rejects_invalid_value_without_mutation(api):
    before_parallel = api.runtime.config.extraction.max_parallel
    before_theme = api.runtime.config.ui.theme

    response = api.client.put(
        "/api/settings",
        headers=AUTH,
        json={"values": {"parallel": 0, "theme": "dark"}},
    )
    assert response.status_code == 400
    assert "parallel" in response.json()["detail"]

    # 整批拒绝：合法的 theme 也不能被写进去
    assert api.runtime.config.extraction.max_parallel == before_parallel
    assert api.runtime.config.ui.theme == before_theme
    assert not api.runtime.config_path.exists()


def test_put_settings_rejects_unknown_key(api):
    response = api.client.put("/api/settings", headers=AUTH, json={"values": {"bogus": 1}})
    assert response.status_code == 400
    assert "bogus" in response.json()["detail"]
    assert not api.runtime.config_path.exists()


# ---- passwords --------------------------------------------------------
def test_password_add_list_delete(api):
    response = api.client.post(
        "/api/passwords",
        headers=AUTH,
        json={"secret": "hunter2", "note": "first", "enabled": True},
    )
    assert response.status_code == 200
    entry = response.json()
    assert entry["secret"] == "hunter2"
    assert entry["note"] == "first"
    assert entry["enabled"] is True
    assert entry["id"]
    assert api.runtime.paths.passwords.exists()

    listing = api.client.get("/api/passwords", headers=AUTH).json()
    assert [item["secret"] for item in listing["library"]] == ["hunter2"]
    assert listing["temp"] == []

    removed = api.client.delete(f"/api/passwords/{entry['id']}", headers=AUTH)
    assert removed.status_code == 200
    assert removed.json() == {"removed": True}
    assert api.client.get("/api/passwords", headers=AUTH).json()["library"] == []

    again = api.client.delete(f"/api/passwords/{entry['id']}", headers=AUTH)
    assert again.json() == {"removed": False}


def test_password_delete_by_secret(api):
    api.client.post("/api/passwords", headers=AUTH, json={"secret": "by-secret"})
    removed = api.client.delete("/api/passwords/by-secret", headers=AUTH)
    assert removed.json() == {"removed": True}


def test_password_update(api):
    entry = api.client.post(
        "/api/passwords", headers=AUTH, json={"secret": "old", "note": "n"}
    ).json()
    response = api.client.put(
        f"/api/passwords/{entry['id']}",
        headers=AUTH,
        json={"secret": "new", "note": "updated"},
    )
    assert response.status_code == 200
    assert response.json()["secret"] == "new"
    assert response.json()["note"] == "updated"
    listing = api.client.get("/api/passwords", headers=AUTH).json()["library"]
    assert [item["secret"] for item in listing] == ["new"]


def test_password_apply_replaces_temp(api):
    api.client.post("/api/passwords/apply", headers=AUTH, json={"secrets": ["a"]})
    api.client.post("/api/passwords/apply", headers=AUTH, json={"secrets": ["b"]})
    assert api.client.get("/api/passwords", headers=AUTH).json()["temp"] == ["b"]


def test_password_empty_secret_is_400(api):
    response = api.client.post("/api/passwords", headers=AUTH, json={"secret": "   "})
    assert response.status_code == 400
    assert "密码" in response.json()["detail"]


def test_password_apply_returns_temp_and_requeued(api):
    api.manager.requeue_result = [
        Task(source=Path("H:/a/x.zip"), id="task-x"),
        Task(source=Path("H:/a/y.zip"), id="task-y"),
    ]
    response = api.client.post(
        "/api/passwords/apply",
        headers=AUTH,
        json={"secrets": ["pw-one", " pw-two ", ""]},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["requeued"] == ["task-x", "task-y"]
    assert set(body["temp"]) == {"pw-one", "pw-two"}
    assert api.manager.requeue_calls == 1
    assert set(api.runtime.temp_passwords.items) == {"pw-one", "pw-two"}
    assert api.store.saved_temp == body["temp"]


def test_temp_passwords_clear(api):
    api.client.post("/api/passwords/apply", headers=AUTH, json={"secrets": ["pw"]})
    assert api.client.get("/api/passwords", headers=AUTH).json()["temp"] == ["pw"]

    response = api.client.post("/api/passwords/temp/clear", headers=AUTH)
    assert response.status_code == 200
    assert response.json() == {"ok": True}
    assert api.client.get("/api/passwords", headers=AUTH).json()["temp"] == []
    assert api.store.cleared_temp is True


# ---- tasks ------------------------------------------------------------
def test_tasks_skipped_branch(api):
    api.manager.skip_stems = {"already-done"}
    response = api.client.post(
        "/api/tasks",
        headers=AUTH,
        json={"paths": ["H:/a/already-done.zip", "H:/a/fresh.zip"], "force": True},
    )
    assert response.status_code == 200
    assert response.json() == {"ids": ["task-fresh"], "skipped": ["task-already-done"]}
    assert api.manager.submitted == [("already-done.zip", True), ("fresh.zip", True)]


def test_tasks_expands_folders_to_archives(api, tmp_path: Path):
    dump = tmp_path / "dump"
    dump.mkdir()
    archive = dump / "RJ01000001.zip"
    archive.write_bytes(b"zip")
    (dump / "readme.txt").write_text("not an archive", encoding="utf-8")

    response = api.client.post("/api/tasks", headers=AUTH, json={"paths": [str(dump)]})
    assert response.status_code == 200
    body = response.json()
    assert body["ids"] == ["task-RJ01000001"]
    assert body["skipped"] == []
    # 目录本身不能进队列，必须展开成里面的压缩包
    assert api.manager.submitted == [("RJ01000001.zip", False)]


def test_tasks_folder_includes_stego_extensions(api, tmp_path: Path):
    dump = tmp_path / "stego"
    dump.mkdir()
    (dump / "hidden.mp4").write_bytes(b"stego")
    (dump / "readme.txt").write_text("x", encoding="utf-8")

    response = api.client.post("/api/tasks", headers=AUTH, json={"paths": [str(dump)]})
    assert response.status_code == 200
    assert response.json()["ids"] == ["task-hidden"]
    assert api.manager.submitted == [("hidden.mp4", False)]


def test_tasks_conflict_when_manager_missing(tmp_path):
    runtime = build_runtime(tmp_path, manager=None)
    service = EngineService(runtime)
    app = create_app(service, TOKEN)
    with TestClient(app) as client:
        response = client.post(
            "/api/tasks", headers=AUTH, json={"paths": ["H:/a/good.zip"]}
        )
        assert response.status_code == 409
        assert "任务管理器" in response.json()["detail"]
        assert client.post("/api/session/pause", headers=AUTH).status_code == 409
        assert client.post(
            "/api/passwords/apply", headers=AUTH, json={"secrets": ["pw"]}
        ).status_code == 409
        assert client.get("/api/snapshot", headers=AUTH).status_code == 200


def test_task_actions(api):
    added = api.client.post(
        "/api/tasks", headers=AUTH, json={"paths": ["H:/a/good.zip"]}
    ).json()
    task_id = added["ids"][0]

    for action in ("retry", "skip", "cancel"):
        response = api.client.post(f"/api/tasks/{task_id}/{action}", headers=AUTH)
        assert response.status_code == 200
        assert response.json() == {"ok": True}

    removed = api.client.delete(f"/api/tasks/{task_id}", headers=AUTH)
    assert removed.status_code == 200
    assert removed.json() == {"removed": 1}

    missing = api.client.post(f"/api/tasks/{task_id}/retry", headers=AUTH)
    assert missing.json() == {"ok": False}
    assert api.client.delete(f"/api/tasks/{task_id}", headers=AUTH).json() == {"removed": 0}


def test_reveal_falls_back_to_output_dir(api, monkeypatch):
    # reveal 在 Windows 上会真的弹资源管理器，测试里换成空操作
    monkeypatch.setattr(
        "prekikoeru.engine.service.os.startfile", lambda *_: None, raising=False
    )
    added = api.client.post(
        "/api/tasks", headers=AUTH, json={"paths": ["H:/a/good.zip"]}
    ).json()
    response = api.client.post(
        "/api/reveal", headers=AUTH, json={"taskId": added["ids"][0]}
    )
    assert response.status_code == 200
    assert Path(response.json()["path"]) == Path(api.runtime.output_dir)


def test_reveal_recycle_target_creates_and_opens(api, monkeypatch, tmp_path: Path):
    monkeypatch.setattr(
        "prekikoeru.engine.service.os.startfile", lambda *_: None, raising=False
    )
    recycle = tmp_path / "recycle"
    api.runtime.config.paths.recycle = str(recycle)
    response = api.client.post("/api/reveal", headers=AUTH, json={"target": "recycle"})
    assert response.status_code == 200
    assert Path(response.json()["path"]) == recycle
    assert recycle.is_dir()


def test_reveal_recycle_without_config_is_404(api):
    api.runtime.config.paths.recycle = ""
    response = api.client.post("/api/reveal", headers=AUTH, json={"target": "recycle"})
    assert response.status_code == 404


def test_retry_rename_accepts_lowercase_rj(api):
    added = api.client.post(
        "/api/tasks", headers=AUTH, json={"paths": ["H:/a/good.zip"]}
    ).json()
    task_id = added["ids"][0]
    response = api.client.post(
        f"/api/tasks/{task_id}/rename", headers=AUTH, json={"rjcode": "rj123456"}
    )
    assert response.status_code == 200
    assert response.json()["task"]["state"] == "done"


def test_retry_rename_rejects_bad_rj(api):
    response = api.client.post(
        "/api/tasks/whatever/rename", headers=AUTH, json={"rjcode": "not-an-rj"}
    )
    assert response.status_code == 400


def test_set_rj_before_extract(api):
    added = api.client.post(
        "/api/tasks", headers=AUTH, json={"paths": ["H:/a/good.zip"]}
    ).json()
    task_id = added["ids"][0]
    response = api.client.post(
        f"/api/tasks/{task_id}/rj", headers=AUTH, json={"rjcode": "rj123456"}
    )
    assert response.status_code == 200
    task = response.json()["task"]
    assert task["rj"] == "RJ123456"
    assert task["rjOverride"] == "RJ123456"
    assert task["hasRj"] is True


def test_metadata_batch_resolves_titles(api):
    class FakeMeta:
        def resolve(self, code, **kwargs):
            return SimpleNamespace(work_name=f"作品{code}")

    api.runtime.metadata = FakeMeta()
    response = api.client.post(
        "/api/metadata/batch", headers=AUTH, json={"rjcodes": ["rj123456", "bogus"]}
    )
    assert response.status_code == 200
    works = response.json()["works"]
    assert works[0] == {"rj": "RJ123456", "title": "作品RJ123456"}
    assert works[1]["rj"] == "BOGUS" and works[1]["title"] == ""


def test_done_event_persists_password_library(api):
    api.service.add_password("secret-pw")
    task = Task(source=Path("H:/a/x.zip"), id="hit-1")
    task.status = TaskStatus.DONE
    api.service.handle_event(TaskEvent(kind="done", task=task))
    saved = api.runtime.paths.passwords.read_text(encoding="utf-8")
    assert "secret-pw" in saved


def test_task_detail_includes_outputs(api, tmp_path: Path):
    output = tmp_path / "result"
    output.mkdir()
    (output / "disc1").mkdir()
    (output / "disc1" / "track.wav").write_bytes(b"x" * 10)
    task = Task(source=tmp_path / "arc.zip", id="detail-1", output_root=output)
    api.service._tasks[task.id] = task

    body = api.client.get(f"/api/tasks/{task.id}", headers=AUTH).json()
    paths = {item["path"] for item in body["outputs"]}
    assert "disc1" in paths
    assert "disc1/track.wav" in paths
    assert body["outputs"][-1]["size"] >= 0


def test_task_detail_returns_plain_password(api, tmp_path: Path):
    """密码明文展示是产品红线：详情返回原值，不做遮罩。"""
    task = Task(source=tmp_path / "arc.7z", id="detail-pw", password="secret-pw", attempts=3)
    api.service._tasks[task.id] = task

    body = api.client.get(f"/api/tasks/{task.id}", headers=AUTH).json()
    assert body["password"] == {"used": True, "secret": "secret-pw", "attempts": 3}


def test_logs_and_batch_done_event(api):
    task = Task(source=Path("H:/a/log.zip"), id="log-1")
    api.service.handle_event(TaskEvent(kind="queued", task=task))
    api.service.handle_event(TaskEvent(kind="batch_done", task=task))

    lines = api.client.get("/api/logs", headers=AUTH).json()["lines"]
    assert any("queued" in line["text"] for line in lines)
    types = [event.type for event in api.service.bus.since(0)]
    assert "batch.done" in types


def test_resume_after_prefers_last_event_id():
    request = Request(
        {"type": "http", "method": "GET", "path": "/api/events", "headers": [(b"last-event-id", b"9")]}
    )
    assert _resume_after(request, 3) == 9
    assert _resume_after(request, 20) == 20
    invalid = Request(
        {"type": "http", "method": "GET", "path": "/api/events", "headers": [(b"last-event-id", b"x")]}
    )
    assert _resume_after(invalid, 3) == 3


def test_session_pause_and_resume(api):
    paused = api.client.post("/api/session/pause", headers=AUTH)
    assert paused.status_code == 200
    assert paused.json()["state"] == "paused"
    assert api.manager.paused is True

    resumed = api.client.post("/api/session/resume", headers=AUTH)
    assert resumed.status_code == 200
    assert resumed.json()["state"] == "idle"
    assert api.manager.paused is False


def test_session_retry_all_endpoint(api):
    t1 = Task(source=Path("H:/a/failed.zip"), id="t-fail", status=TaskStatus.QUEUED)
    api.manager.requeue_result = [t1]
    api.manager.paused = True
    resp = api.client.post("/api/session/retry-all", headers=AUTH)
    assert resp.status_code == 200
    body = resp.json()
    assert body["requeued"] == ["t-fail"]
    assert api.manager.paused is False
