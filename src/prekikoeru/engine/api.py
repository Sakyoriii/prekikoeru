"""FastAPI 应用：只绑本机，全部接口除 health 外需要 token。"""

from __future__ import annotations

import secrets
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from prekikoeru.engine.events import take
from prekikoeru.engine.service import EngineError, EngineService
from prekikoeru.engine.settings import SettingsError

HEARTBEAT_SECONDS = 15.0


class AddTasksBody(BaseModel):
    paths: List[str] = Field(default_factory=list)
    force: bool = False


class TaskPasswordBody(BaseModel):
    secret: str
    remember: bool = False


class RenameBody(BaseModel):
    rjcode: str


class RjCodesBody(BaseModel):
    rjcodes: List[str] = Field(default_factory=list)


class RevealBody(BaseModel):
    taskId: str = ""
    # output | recycle；给了 target 就忽略 taskId
    target: Optional[str] = None


class SettingsBody(BaseModel):
    values: Dict[str, Any] = Field(default_factory=dict)


class SettingsTextBody(BaseModel):
    text: str = ""


class PasswordBody(BaseModel):
    secret: str
    note: str = ""
    enabled: bool = True


class PasswordUpdateBody(BaseModel):
    secret: Optional[str] = None
    note: Optional[str] = None


class ApplyPasswordsBody(BaseModel):
    secrets: List[str] = Field(default_factory=list)


def _resume_after(request: Request, after: int) -> int:
    """EventSource 重连带 Last-Event-ID；优先用它，避免从旧 after 重复回放。"""
    last_id = request.headers.get("last-event-id")
    if last_id:
        try:
            after = max(after, int(last_id))
        except ValueError:
            pass
    return after


def create_app(
    service: EngineService,
    token: str,
    ui_path: Optional[Path] = None,
) -> FastAPI:
    app = FastAPI(title="prekikoeru engine", docs_url=None, redoc_url=None, openapi_url=None)

    # 仅放行本机回环源与本地 file://（Origin: null），拦截外部网页跨域探测
    app.add_middleware(
        CORSMiddleware,
        allow_origin_regex=r"^(https?://(127\.0\.0\.1|localhost)(:\d+)?|null)$",
        allow_methods=["*"],
        allow_headers=["*"],
    )

    class _NoReferrerMiddleware:
        """纯 ASGI 注入 Referrer-Policy：不经过 BaseHTTPMiddleware，不干扰 /api/events SSE 流。"""

        def __init__(self, inner_app: Any) -> None:
            self.app = inner_app

        async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
            if scope["type"] != "http":
                await self.app(scope, receive, send)
                return

            async def send_with_header(message: Any) -> None:
                if message["type"] == "http.response.start":
                    headers = list(message.get("headers") or [])
                    if not any(k.lower() == b"referrer-policy" for k, _ in headers):
                        headers.append((b"referrer-policy", b"no-referrer"))
                    message = {**message, "headers": headers}
                await send(message)

            await self.app(scope, receive, send_with_header)

    app.add_middleware(_NoReferrerMiddleware)

    @app.exception_handler(Exception)
    async def unhandled(_: Request, exc: Exception) -> JSONResponse:
        # 兜底：异常也要走 ExceptionMiddleware（在 CORS 里层），否则浏览器只看到 CORS 错误。
        return JSONResponse(
            {"detail": str(exc)},
            status_code=500,
            headers={"Referrer-Policy": "no-referrer"},
        )

    def require_token(request: Request, t: Optional[str] = Query(default=None)) -> None:
        supplied = request.headers.get("X-PK-Token") or t
        if not supplied or not secrets.compare_digest(
            supplied.encode("utf-8"), token.encode("utf-8")
        ):
            raise HTTPException(status_code=401, detail="token 无效")

    def fail(err: Exception) -> HTTPException:
        if isinstance(err, EngineError):
            return HTTPException(status_code=err.status, detail=err.message)
        if isinstance(err, SettingsError):
            return HTTPException(status_code=400, detail=str(err))
        return HTTPException(status_code=500, detail=str(err))

    if ui_path is not None and ui_path.is_file():

        @app.get("/", include_in_schema=False)
        def index() -> FileResponse:
            # 同一个源上把单文件界面发出去：省掉 CORS，也让 file:// 的那堆限制消失
            return FileResponse(ui_path, media_type="text/html")

    @app.get("/api/health")
    def health() -> Dict[str, Any]:
        return service.health()

    @app.get("/api/snapshot", dependencies=[Depends(require_token)])
    def snapshot() -> Dict[str, Any]:
        return service.snapshot()

    @app.get("/api/tasks/{task_id}", dependencies=[Depends(require_token)])
    def task_detail(task_id: str) -> Dict[str, Any]:
        try:
            return service.detail(task_id)
        except Exception as err:  # noqa: BLE001
            raise fail(err) from err

    @app.get("/api/logs", dependencies=[Depends(require_token)])
    def logs(limit: int = Query(default=200, ge=1, le=2000)) -> Dict[str, Any]:
        return {"lines": service.logs(limit)}

    @app.get("/api/diagnostics", dependencies=[Depends(require_token)])
    def diagnostics() -> Dict[str, Any]:
        return service.diagnostics()

    @app.get("/api/about", dependencies=[Depends(require_token)])
    def about() -> Dict[str, Any]:
        return service.about()

    # ---- 写操作 ---------------------------------------------------------
    @app.post("/api/tasks", dependencies=[Depends(require_token)])
    def add_tasks(body: AddTasksBody) -> Dict[str, Any]:
        try:
            return service.add_tasks(body.paths, force=body.force)
        except Exception as err:  # noqa: BLE001 - 统一转 HTTP
            raise fail(err) from err

    @app.post("/api/tasks/{task_id}/password", dependencies=[Depends(require_token)])
    def task_password(task_id: str, body: TaskPasswordBody) -> Dict[str, Any]:
        try:
            service.set_task_password(task_id, body.secret, body.remember)
            return {"ok": True}
        except Exception as err:  # noqa: BLE001
            raise fail(err) from err

    @app.post("/api/tasks/{task_id}/rename", dependencies=[Depends(require_token)])
    def retry_rename(task_id: str, body: RenameBody) -> Dict[str, Any]:
        try:
            return {"task": service.retry_rename(task_id, body.rjcode)}
        except Exception as err:  # noqa: BLE001
            raise fail(err) from err

    @app.post("/api/tasks/{task_id}/rj", dependencies=[Depends(require_token)])
    def set_rj(task_id: str, body: RenameBody) -> Dict[str, Any]:
        try:
            return {"task": service.set_rj(task_id, body.rjcode)}
        except Exception as err:  # noqa: BLE001
            raise fail(err) from err

    @app.post("/api/metadata/batch", dependencies=[Depends(require_token)])
    def metadata_batch(body: RjCodesBody) -> Dict[str, Any]:
        return {"works": service.resolve_rj_titles(body.rjcodes)}

    @app.post("/api/tasks/{task_id}/retry", dependencies=[Depends(require_token)])
    def retry(task_id: str) -> Dict[str, Any]:
        try:
            return {"ok": service.retry(task_id)}
        except Exception as err:  # noqa: BLE001
            raise fail(err) from err

    @app.post("/api/tasks/{task_id}/skip", dependencies=[Depends(require_token)])
    def skip(task_id: str) -> Dict[str, Any]:
        try:
            return {"ok": service.skip(task_id)}
        except Exception as err:  # noqa: BLE001
            raise fail(err) from err

    @app.post("/api/tasks/{task_id}/cancel", dependencies=[Depends(require_token)])
    def cancel(task_id: str) -> Dict[str, Any]:
        try:
            return {"ok": service.cancel(task_id)}
        except Exception as err:  # noqa: BLE001
            raise fail(err) from err

    @app.post("/api/tasks/clear", dependencies=[Depends(require_token)])
    def clear_tasks() -> Dict[str, Any]:
        try:
            return {"removed": service.clear_tasks()}
        except Exception as err:  # noqa: BLE001
            raise fail(err) from err

    @app.delete("/api/tasks/{task_id}", dependencies=[Depends(require_token)])
    def remove(task_id: str) -> Dict[str, Any]:
        try:
            return {"removed": service.remove(task_id)}
        except Exception as err:  # noqa: BLE001
            raise fail(err) from err

    @app.post("/api/reveal", dependencies=[Depends(require_token)])
    def reveal(body: RevealBody) -> Dict[str, Any]:
        try:
            return {"path": service.reveal(body.taskId, target=body.target)}
        except Exception as err:  # noqa: BLE001
            raise fail(err) from err

    @app.post("/api/session/start", dependencies=[Depends(require_token)])
    def start() -> Dict[str, Any]:
        try:
            return service.start()
        except Exception as err:  # noqa: BLE001
            raise fail(err) from err

    @app.post("/api/session/retry-all", dependencies=[Depends(require_token)])
    def retry_all() -> Dict[str, Any]:
        try:
            return service.retry_all()
        except Exception as err:  # noqa: BLE001
            raise fail(err) from err

    @app.post("/api/session/pause", dependencies=[Depends(require_token)])
    def pause() -> Dict[str, Any]:
        try:
            return service.pause()
        except Exception as err:  # noqa: BLE001
            raise fail(err) from err

    @app.post("/api/session/resume", dependencies=[Depends(require_token)])
    def resume() -> Dict[str, Any]:
        try:
            return service.resume()
        except Exception as err:  # noqa: BLE001
            raise fail(err) from err

    @app.put("/api/settings", dependencies=[Depends(require_token)])
    def put_settings(body: SettingsBody) -> Dict[str, Any]:
        try:
            settings = service.save_settings(body.values)
            return {"settings": settings, "warnings": service.settings_warnings(body.values)}
        except Exception as err:  # noqa: BLE001
            raise fail(err) from err

    @app.post("/api/settings/validate", dependencies=[Depends(require_token)])
    def validate_settings(body: SettingsBody) -> Dict[str, Any]:
        return {
            "errors": service.validate_settings(body.values),
            "warnings": service.settings_warnings(body.values),
        }

    @app.post("/api/settings/export", dependencies=[Depends(require_token)])
    def export_settings(body: SettingsBody) -> Dict[str, Any]:
        try:
            return {"text": service.export_settings_yaml(body.values)}
        except Exception as err:  # noqa: BLE001
            raise fail(err) from err

    @app.post("/api/settings/import", dependencies=[Depends(require_token)])
    def import_settings(body: SettingsTextBody) -> Dict[str, Any]:
        try:
            return {"settings": service.import_settings_yaml(body.text)}
        except Exception as err:  # noqa: BLE001
            raise fail(err) from err

    # ---- 密码 -----------------------------------------------------------
    @app.get("/api/passwords", dependencies=[Depends(require_token)])
    def list_passwords() -> Dict[str, Any]:
        return service.passwords()

    @app.post("/api/passwords", dependencies=[Depends(require_token)])
    def add_password(body: PasswordBody) -> Dict[str, Any]:
        try:
            return service.add_password(body.secret, note=body.note, enabled=body.enabled)
        except Exception as err:  # noqa: BLE001
            raise fail(err) from err

    @app.delete("/api/passwords/{ident}", dependencies=[Depends(require_token)])
    def remove_password(ident: str) -> Dict[str, Any]:
        return {"removed": service.remove_password(ident)}

    @app.put("/api/passwords/{ident}", dependencies=[Depends(require_token)])
    def update_password(ident: str, body: PasswordUpdateBody) -> Dict[str, Any]:
        try:
            return service.update_password(ident, secret=body.secret, note=body.note)
        except Exception as err:  # noqa: BLE001
            raise fail(err) from err

    @app.post("/api/passwords/apply", dependencies=[Depends(require_token)])
    def apply_passwords(body: ApplyPasswordsBody) -> Dict[str, Any]:
        try:
            return service.apply_temp_passwords(body.secrets)
        except Exception as err:  # noqa: BLE001
            raise fail(err) from err

    @app.post("/api/passwords/temp/clear", dependencies=[Depends(require_token)])
    def clear_temp() -> Dict[str, Any]:
        service.clear_temp_passwords()
        return {"ok": True}

    # ---- 事件流 ---------------------------------------------------------
    @app.get("/api/events", dependencies=[Depends(require_token)])
    def events(request: Request, after: int = Query(default=0, ge=0)) -> StreamingResponse:
        after = _resume_after(request, after)

        def stream():
            q = service.bus.subscribe()
            try:
                for event in service.bus.since(after):
                    yield event.to_sse()
                yield ": connected\n\n"
                while True:
                    event = take(q, HEARTBEAT_SECONDS)
                    if event is None:
                        yield ": ping\n\n"
                        continue
                    yield event.to_sse()
            finally:
                service.bus.unsubscribe(q)

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    return app
