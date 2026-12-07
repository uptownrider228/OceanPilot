"""Phase 06: local HTTP adapter for the existing logistics Agent."""

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime
from ipaddress import ip_address
import logging
import re
from threading import Lock
from time import monotonic
from typing import Annotated, Literal
from uuid import UUID

from fastapi import FastAPI, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from agent_loop import LogisticsAgent, _credentials, _redactor
from backend_payloads import ResponseBlock, project_blocks
from backend_sessions import (
    SessionBusy, SessionCapacity, SessionNotFound, SessionStore, SessionStoreClosed, SessionTimedOut,
)
from backend_workspace import (
    MonitoringSelection, MonitoringView, ShipmentsView, SourcesView, TrackingView, WorkspaceError, WorkspaceRequest,
    WorkspaceService,
)
from feature_flags import feishu_integration_enabled
from llm_client import LLMError, verify_model
from llm_config import ModelConfigError, load_model_registry
from source_catalog import SourceCatalog, SourceProblem
from source_http import ProfileCookie, ProfileSessions
from source_routes import routes as source_routes
from source_agent import agent_mutation

_LOGGER = logging.getLogger(__name__)
_LOOPBACK_HOST = re.compile(r"(?:localhost|127\.0\.0\.1|\[::1\])(?::[0-9]{1,5})?", re.I)
_REQUEST_LIMIT = 64 * 1024
_JSON_POST_PATHS = {"/api/chat", "/api/sessions", "/api/workspace/sources/check",
                    "/api/workspace/tracking", "/api/workspace/monitoring/refresh"}


class ErrorInfo(BaseModel):
    code: str
    message: str


class ErrorResponse(BaseModel):
    error: ErrorInfo


def api_error(status, code, message):
    return JSONResponse(status_code=status, content={"error": {"code": code, "message": message}},
                        headers={"Cache-Control": "no-store"})


class ApiProblem(Exception):
    def __init__(self, status, code, message):
        self.status, self.code, self.message = status, code, message


class ModelUnavailable(Exception):
    pass


class _RequestRejected(Exception):
    def __init__(self, status, code, message):
        self.status, self.code, self.message = status, code, message


class LocalOnly:
    """Reject non-local clients, foreign Host/Origin and oversized JSON before routing."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = scope.get("headers", [])

        def all_headers(name):
            return [v.decode("latin-1") for k, v in headers if k.lower() == name]

        hosts = all_headers(b"host")
        origins = all_headers(b"origin")
        peer = scope.get("client")
        try:
            loopback = bool(peer and ip_address(peer[0]).is_loopback)
        except (TypeError, ValueError):
            loopback = False
        if not loopback or len(hosts) != 1 or not _LOOPBACK_HOST.fullmatch(hosts[0]):
            await api_error(403, "local_only", "服务只接受本机回环请求。")(scope, receive, send)
            return
        if origins and origins != [f'{scope["scheme"]}://{hosts[0]}']:
            await api_error(403, "origin_not_allowed", "此阶段只接受同源浏览器请求。")(scope, receive, send)
            return
        method, path = scope["method"], scope["path"]
        source_json = path.startswith("/api/data-sources/") and path != "/api/data-sources/upload"
        if ((method == "PUT" and path == "/api/workspace/monitoring/targets")
                or (method == "POST" and (path in _JSON_POST_PATHS or source_json))):
            lengths = all_headers(b"content-length")
            if lengths and (len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,10}", lengths[0])
                            or int(lengths[0]) > _REQUEST_LIMIT):
                await api_error(413, "body_too_large", "请求体最多 64 KiB。")(scope, receive, send)
                return

            async def read_bounded():
                body = bytearray()
                while True:
                    event = await receive()
                    if event["type"] == "http.disconnect":
                        return None
                    chunk = event.get("body", b"")
                    if len(chunk) > _REQUEST_LIMIT - len(body):
                        raise _RequestRejected(413, "body_too_large", "请求体最多 64 KiB。")
                    body.extend(chunk)
                    if not event.get("more_body", False):
                        return bytes(body)

            try:
                body = await asyncio.wait_for(read_bounded(), 10)
            except TimeoutError:
                await api_error(408, "body_timeout", "接收请求体超时。")(scope, receive, send)
                return
            except _RequestRejected as error:
                await api_error(error.status, error.code, error.message)(scope, receive, send)
                return
            if body is None:
                return
            types = all_headers(b"content-type")
            if body and (len(types) != 1 or types[0].split(";", 1)[0].strip().lower() != "application/json"):
                await api_error(415, "json_required", "请使用 application/json。")(scope, receive, send)
                return
            original_receive = receive
            delivered = False

            async def replay():
                nonlocal delivered
                if not delivered:
                    delivered = True
                    return {"type": "http.request", "body": body, "more_body": False}
                return await original_receive()

            receive = replay
        started = False

        async def send_local(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                preserved = [(k, v) for k, v in message.get("headers", [])
                             if k.lower() not in (b"cache-control", b"x-content-type-options")]
                message = {**message, "headers": [*preserved,
                                                  (b"cache-control", b"no-store"),
                                                  (b"x-content-type-options", b"nosniff")]}
            await send(message)

        try:
            await self.app(scope, receive, send_local)
        except Exception as error:
            _LOGGER.error("Unexpected local HTTP handler failure: %s", type(error).__name__)
            if not started:
                await api_error(500, "internal_error", "后端发生内部错误。")(scope, receive, send)
            else:
                raise RuntimeError("A local response failed after it started.") from None


class _ModelAccess:
    """Native whitelist gate; only a verified profile reaches Agent.ask."""

    def __init__(self, registry, verifier):
        self.registry, self._verify = registry, verifier
        self._locks = {m["id"]: Lock() for m in registry.models()}
        self._retry_at = {}

    def candidate(self, model_id):
        try:
            return self.registry.candidate(model_id).id
        except ModelConfigError:
            raise ApiProblem(422, "model_not_allowed", "请选择已配置的模型 ID。") from None

    def ensure(self, model_id):
        # Model verification and its lock are entered only in a bounded worker thread.
        with self._locks[model_id]:
            try:
                self.registry.select(model_id)
                return
            except ModelConfigError:
                pass
            if self._retry_at.get(model_id, 0) > monotonic():
                raise ModelUnavailable()
            try:
                self._verify(self.registry, model_id)
                self.registry.select(model_id)
            except (LLMError, ModelConfigError):
                self._retry_at[model_id] = monotonic() + 30
                raise ModelUnavailable() from None


class InputModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=False)


ModelId = Annotated[str, Field(strict=True, min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_.-]+$")]


class CreateSession(InputModel):
    title: Annotated[str, Field(strict=True, min_length=1, max_length=120)] | None = None
    model_id: ModelId | None = None


class ChatRequest(InputModel):
    session_id: UUID
    message: Annotated[str, Field(strict=True, min_length=1, max_length=3000)]
    model_id: ModelId | None = None


class HealthResponse(BaseModel):
    status: Literal["ok", "degraded"]
    service: str = "international-logistics-agent"
    session_storage: Literal["memory"] = "memory"
    model_registry_configured: bool


class ModelInfo(BaseModel):
    id: str
    provider: str
    model: str
    verified: bool


class ModelsResponse(BaseModel):
    default_model_id: str
    models: list[ModelInfo]


class SessionSummary(BaseModel):
    id: str
    title: str | None
    model_id: str
    created_at: datetime
    updated_at: datetime
    busy: bool
    turn_count: int


class SessionMessage(BaseModel):
    prompt: str
    response: str
    model_id: str
    status: str
    created_at: datetime


class SessionDetail(SessionSummary):
    turns: list[SessionMessage]


class SessionList(BaseModel):
    sessions: list[SessionSummary]


class TokenUsage(BaseModel):
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int


class ToolStatus(BaseModel):
    name: str
    status: str
    elapsed_ms: int


class ChatResponse(BaseModel):
    session_id: str
    model_id: str
    status: str
    text: str
    blocks: list[ResponseBlock]
    elapsed_ms: int
    llm_requests: int
    feishu_reads: int
    safecube_requests: int
    usage: TokenUsage | None
    tools: list[ToolStatus]
    proposal: dict | None = None


def _summary(view):
    return SessionSummary(id=view.id, title=view.title, model_id=view.model_id, created_at=view.created_at,
                          updated_at=view.updated_at, busy=view.busy, turn_count=len(view.turns))


def _detail(view):
    return SessionDetail(**_summary(view).model_dump(), turns=[
        SessionMessage.model_validate(item, from_attributes=True) for item in view.turns
    ])


def create_app(*, registry_factory=load_model_registry, agent_factory=None, verifier=verify_model,
               store_options=None, workspace_factory=None, source_catalog_factory=None, feishu_enabled=None):
    """An injectable app factory so tests can run the real routing without credentials."""

    enabled = feishu_integration_enabled() if feishu_enabled is None else feishu_enabled is True

    @asynccontextmanager
    async def lifespan(application):
        application.state.model_access = None
        application.state.sessions = None
        application.state.workspace = workspace_factory() if workspace_factory is not None else None
        if workspace_factory is not None:
            application.state.source_catalog = None
        elif source_catalog_factory is None:
            application.state.source_catalog = SourceCatalog(feishu_enabled=enabled)
        else:
            catalog = source_catalog_factory()
            if catalog.feishu_enabled != enabled:
                raise ValueError("The injected source catalog must match the app's Feishu feature flag.")
            application.state.source_catalog = catalog
        application.state.profile_sessions = ProfileSessions()
        application.state.create_store = lambda _workspace, _generation: None
        try:
            registry = registry_factory()
        except ModelConfigError:
            _LOGGER.warning("Local model registry is not configured.")
        else:
            access = _ModelAccess(registry, verifier)
            secrets = _credentials() | {registry.candidate(m["id"]).api_key for m in registry.models()}
            redact = _redactor(sorted((s for s in secrets if s), key=len, reverse=True))
            options = {"request_timeout": 120.0, **(store_options or {})}

            def create_store(workspace, generation):
                if agent_factory is not None:
                    factory = lambda: agent_factory(registry)
                elif workspace is not None:
                    factory = lambda: LogisticsAgent(
                        registry, capture_evidence=True, workspace_aware=True, autonomous=True,
                        tool_factory=lambda: workspace.tool_session(generation),
                        mutation_handler=lambda prompt, change: agent_mutation(workspace.profile, generation, prompt, change),
                    )
                else:
                    factory = lambda: LogisticsAgent(registry, capture_evidence=True)
                return SessionStore(factory, ensure_model=access.ensure, sanitize=redact, **options)

            application.state.model_access = access
            application.state.create_store = create_store
            if workspace_factory is not None:
                application.state.sessions = create_store(None, None)
        try:
            yield
        finally:
            await application.state.profile_sessions.close()
            if application.state.workspace is not None:
                application.state.workspace.close()
            if application.state.sessions is not None:
                await application.state.sessions.aclose()

    app = FastAPI(title="International Logistics Agent", version="1.0.0", lifespan=lifespan,
                  description="Local-only. Data sources and sessions are isolated by browser profile.")
    app.state.feishu_enabled = enabled and workspace_factory is None
    app.add_middleware(ProfileCookie)
    app.add_middleware(LocalOnly)

    @app.exception_handler(WorkspaceError)
    @app.exception_handler(ApiProblem)
    @app.exception_handler(SourceProblem)
    async def handle_problem(_request, error):
        return api_error(error.status, error.code, error.message)

    @app.exception_handler(RequestValidationError)
    async def handle_validation(_request, _error):
        # Pydantic errors include the submitted value; do not reflect it or arbitrary field names.
        return api_error(422, "invalid_request", "请求字段无效，请核对接口定义。")

    def get_profile(request):
        return request.state.source_profile

    def context(request):
        return request.app.state.profile_sessions.context(request, request.app.state.create_store)

    def workspace_for(request):
        return request.app.state.workspace or context(request).workspace

    def verify_generation(request):
        current = getattr(request.state, "profile_context", None)
        if current is not None and current.generation != get_profile(request).generation:
            raise ApiProblem(409, "source_changed", "The source changed. Start a new chat or retry the workspace.")

    def state(request):
        access = request.app.state.model_access
        if access is None:
            raise ApiProblem(503, "model_config_unavailable", "后端模型配置尚未就绪。")
        store = request.app.state.sessions or context(request).sessions
        return store, access

    if workspace_factory is None:
        app.include_router(source_routes(get_profile, workspace_for, feishu_enabled=enabled))

    @app.get("/health", response_model=HealthResponse)
    async def health(request: Request):
        up = request.app.state.model_access is not None
        return HealthResponse(status="ok" if up else "degraded", model_registry_configured=up)

    @app.get("/api/profile", status_code=204, include_in_schema=False)
    async def browser_profile():
        return Response(status_code=204)

    @app.get("/api/models", response_model=ModelsResponse, responses={503: {"model": ErrorResponse}})
    async def get_models(request: Request):
        access = request.app.state.model_access
        if access is None:
            raise ApiProblem(503, "model_config_unavailable", "后端模型配置尚未就绪。")
        return ModelsResponse(default_model_id=access.registry.default_id, models=access.registry.models())

    @app.post("/api/sessions", response_model=SessionDetail, status_code=201,
              responses={422: {"model": ErrorResponse}, 429: {"model": ErrorResponse}, 503: {"model": ErrorResponse}})
    async def create_session(request: Request, body: CreateSession | None = None):
        store, access = state(request)
        body = body or CreateSession()
        return _detail(store.create(access.candidate(body.model_id), title=body.title))

    @app.get("/api/sessions", response_model=SessionList)
    async def list_sessions(request: Request):
        store, _ = state(request)
        return SessionList(sessions=[_summary(view) for view in store.list()])

    @app.get("/api/sessions/{session_id}", response_model=SessionDetail, responses={404: {"model": ErrorResponse}})
    async def get_session(session_id: UUID, request: Request):
        store, _ = state(request)
        return _detail(store.get(str(session_id)))

    @app.delete("/api/sessions/{session_id}", status_code=204,
                responses={404: {"model": ErrorResponse}, 409: {"model": ErrorResponse}})
    async def delete_session(session_id: UUID, request: Request):
        store, _ = state(request)
        store.delete(str(session_id))
        return Response(status_code=204)

    @app.post("/api/chat", response_model=ChatResponse, responses={
        status: {"model": ErrorResponse} for status in (404, 409, 422, 429, 502, 503, 504)
    })
    async def chat(body: ChatRequest, request: Request):
        store, access = state(request)
        selected = access.candidate(body.model_id) if body.model_id is not None else None
        result = await store.chat(str(body.session_id), body.message, model_id=selected)
        verify_generation(request)
        turn = result.turn
        if turn.status == "timeout":
            raise ApiProblem(504, "chat_timeout", "本轮查询超时，未写入对话记录。")
        if turn.status == "llm_error":
            raise ApiProblem(502, "model_call_failed", "模型接口未返回可用结果。")
        if turn.status == "tool_error":
            raise ApiProblem(502, "tool_failed", "本轮工具调用失败，未写入对话记录。")
        blocks = project_blocks(turn)
        workspace_for(request).note_chat(blocks, turn.tool_io.safecube_requests)
        return ChatResponse(
            session_id=result.session.id, model_id=turn.model_id, status=turn.status, text=turn.text,
            blocks=blocks, elapsed_ms=turn.elapsed_ms, llm_requests=turn.llm_requests,
            feishu_reads=turn.tool_io.feishu_reads, safecube_requests=turn.tool_io.safecube_requests,
            usage=TokenUsage.model_validate(turn.usage, from_attributes=True) if turn.usage else None,
            tools=[ToolStatus.model_validate(call, from_attributes=True) for call in turn.calls],
            proposal=turn.proposal,
        )

    @app.get("/api/workspace/sources", response_model=SourcesView)
    async def data_sources(request: Request):
        return workspace_for(request).sources()

    @app.post("/api/workspace/sources/check", response_model=SourcesView)
    async def check_data_sources(request: Request):
        workspace = workspace_for(request)
        return await workspace.run(workspace.check_sources)

    @app.get("/api/workspace/shipments", response_model=ShipmentsView)
    async def personal_shipments(request: Request):
        workspace = workspace_for(request)
        result = await workspace.run(workspace.shipments)
        verify_generation(request)
        return result

    @app.post("/api/workspace/tracking", response_model=TrackingView)
    async def lookup_tracking(body: WorkspaceRequest, request: Request):
        workspace = workspace_for(request)
        result = await workspace.run(workspace.tracking, body)
        verify_generation(request)
        return result

    @app.get("/api/workspace/monitoring", response_model=MonitoringView)
    async def eta_monitoring(request: Request,
                             sandbox_number: Annotated[str, Query(min_length=1, max_length=20)] | None = None):
        workspace = workspace_for(request)
        result = await workspace.run(workspace.monitoring, sandbox_number)
        verify_generation(request)
        return result

    @app.put("/api/workspace/monitoring/targets", response_model=MonitoringSelection)
    async def update_monitoring_targets(body: MonitoringSelection, request: Request):
        workspace = workspace_for(request)
        if not hasattr(workspace, "set_monitoring_targets"):
            raise ApiProblem(404, "not_found", "This workspace does not support selecting monitoring targets.")
        result = await workspace.run(workspace.set_monitoring_targets, body.container_numbers)
        verify_generation(request)
        return result

    @app.post("/api/workspace/monitoring/refresh", response_model=TrackingView)
    async def refresh_eta(body: WorkspaceRequest, request: Request):
        workspace = workspace_for(request)
        result = await workspace.run(workspace.tracking, body, True)
        verify_generation(request)
        return result

    def register_error(exc_type, status, code, message):
        async def handler(_request, _error):
            return api_error(status, code, message)

        app.add_exception_handler(exc_type, handler)

    register_error(SessionNotFound, 404, "session_not_found", "会话不存在、已过期或已删除。")
    register_error(SessionBusy, 409, "session_busy", "此会话仍在处理上一轮，请稍后重试。")
    register_error(SessionCapacity, 429, "capacity_limit", "本地服务的会话或并发已满，请稍后重试。")
    register_error(SessionStoreClosed, 503, "session_store_unavailable", "本地会话服务正在关闭。")
    register_error(SessionTimedOut, 504, "chat_timeout", "本轮查询超时，未写入对话记录。")
    register_error(ModelUnavailable, 503, "model_verification_failed", "所选模型尚未通过此进程的原生工具验证。")
    return app


app = create_app()
