"""Attach browser-scoped catalog and isolated Agent memory to HTTP without leaking IDs."""

import asyncio
from dataclasses import dataclass

from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse

from source_catalog import SourceProblem
from source_workspace import DynamicWorkspace

COOKIE = "oceanpilot_local_profile"
CALLBACK = "/api/data-sources/feishu/callback"


class ProfileCookie:
    """Opaque first-party local profile, not an enterprise authentication system."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if (scope["type"] != "http" or not scope["path"].startswith("/api/") or
                (scope["path"] == "/api/models" and scope["method"] == "GET")):
            return await self.app(scope, receive, send)
        path = scope["path"]
        if (not scope["app"].state.feishu_enabled and path.startswith(
                ("/api/data-sources/feishu/", "/api/data-sources/proposals/"))):
            result = JSONResponse(status_code=404,
                                  content={"error": {"code": "not_found", "message": "This endpoint is unavailable."}})
            return await result(scope, receive, send)
        hub = scope["app"].state.source_catalog
        if hub is None:  # Existing injectable Phase 07 workspace tests.
            return await self.app(scope, receive, send)
        req = Request(scope)
        is_callback = scope["path"] == CALLBACK and scope["method"] == "GET"
        try:
            cookie, profile, fresh = hub.get(req.cookies.get(COOKIE), create=not is_callback)
        except SourceProblem as error:
            result = JSONResponse(status_code=error.status,
                                  content={"error": {"code": error.code, "message": error.message}})
            return await result(scope, receive, send)
        if profile is None:
            return await RedirectResponse("/?sources=1&oauth=denied", status_code=303,
                                          headers={"Referrer-Policy": "no-referrer"})(scope, receive, send)
        req.state.source_profile = profile
        req.state.existing_profile = not fresh

        async def cookie_send(message):
            if fresh and message["type"] == "http.response.start":
                secure = "; Secure" if scope["scheme"] == "https" else ""
                value = f"{COOKIE}={cookie}; Path=/; Max-Age=2592000; HttpOnly; SameSite=Lax{secure}"
                message = {**message, "headers": [*message.get("headers", ()), (b"set-cookie", value.encode())]}
            await send(message)

        return await self.app(scope, receive, cookie_send)


@dataclass
class ProfileContext:
    generation: int
    workspace: DynamicWorkspace
    sessions: object | None


class ProfileSessions:
    """Rotate profile-specific Agent context when source selection changes."""

    def __init__(self):
        self.contexts = {}
        self.closing = set()

    def context(self, request, create_store):
        cached = getattr(request.state, "profile_context", None)
        if cached is not None:
            return cached
        profile = request.state.source_profile
        key = profile.path.name
        current = self.contexts.get(key)
        generation = profile.generation
        if current is None or current.generation != generation:
            if current is not None:
                current.workspace.close()
                if current.sessions is not None:
                    task = asyncio.create_task(current.sessions.aclose())
                    self.closing.add(task)
                    task.add_done_callback(self.closing.discard)
            workspace = DynamicWorkspace(profile, generation)
            current = ProfileContext(generation, workspace, create_store(workspace, generation))
            self.contexts[key] = current
        request.state.profile_context = current
        return current

    async def close(self):
        for context in self.contexts.values():
            context.workspace.close()
            if context.sessions is not None:
                await context.sessions.aclose()
        if self.closing:
            await asyncio.gather(*self.closing, return_exceptions=True)
