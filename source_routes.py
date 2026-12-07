"""Same-origin Data Sources HTTP endpoints; the browser never receives delegated tokens."""

import asyncio
from typing import Annotated, Literal
from urllib.parse import unquote

from fastapi import APIRouter, Query, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, ConfigDict, Field

from source_catalog import MAX_ACTIVE_SHEETS, MAX_BATCH_SHEETS, SourceProblem, UPLOAD_LIMIT


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


Short = Annotated[str, Field(min_length=1, max_length=140)]
Purpose = Literal["ledger", "tracker"]
FileKind = Literal["xlsx", "csv"]


class Selection(Input):
    draft_id: Short
    sheet_id: Short
    purpose: Purpose
    mapping: dict[str, int] | None = None


class PreviewSelection(Selection):
    reuse_source_id: Short | None = None


class BatchSheet(Input):
    sheet_id: Short
    purpose: Purpose
    mapping: dict[str, int] | None = None
    reuse_source_id: Short | None = None


class BatchSelection(Input):
    draft_id: Short
    sheets: Annotated[list[BatchSheet], Field(min_length=1, max_length=MAX_BATCH_SHEETS)]
    replace_source_ids: Annotated[list[Short], Field(max_length=MAX_ACTIVE_SHEETS)] = Field(default_factory=list)


class Inspect(Input):
    url: Annotated[str, Field(min_length=1, max_length=1800)]


class Consent(Input):
    purpose: Literal["read", "write"]
    proposal_id: Short | None = None


class Demo(Input):
    enabled: bool


class Edits(Input):
    operations: Annotated[list[dict], Field(min_length=1, max_length=50)]


class Filter(Input):
    source_rows: Annotated[list[Annotated[int, Field(ge=2)]], Field(min_length=1, max_length=5000)]
    format: FileKind


class NewProposal(Input):
    source_id: Short
    container_number: Short
    field: Literal["eta", "transport_status"]
    value: Annotated[str, Field(min_length=1, max_length=120)]


class Decision(Input):
    decision: Literal["allow", "cancel"]


def download_response(raw, kind, version):
    content_type = "text/csv; charset=utf-8" if kind == "csv" else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    return Response(raw, media_type=content_type, headers={"Content-Disposition": f'attachment; filename="oceanpilot-{version}.{kind}"'})


def routes(get_profile, get_workspace, *, feishu_enabled=False):
    router = APIRouter(prefix="/api/data-sources", tags=["data sources"])

    feishu = APIRouter()

    async def work(request, method, *arguments):
        profile = get_profile(request)
        workspace = get_workspace(request)
        return await workspace.run(getattr(profile, method), *arguments)

    @router.get("")
    async def describe(request: Request):
        return await work(request, "describe")

    @router.get("/views")
    async def views(request: Request):
        return await work(request, "business_views")

    @router.post("/upload")
    async def upload(request: Request):
        if request.headers.get("content-type", "").split(";")[0].lower() != "application/octet-stream":
            raise SourceProblem(415, "upload_content_type", "Send one file as application/octet-stream.")
        name = request.headers.get("x-filename") or ""
        if not 0 < len(name) <= 1200:
            raise SourceProblem(422, "upload_filename", "Supply an XLSX or CSV filename.")
        length = request.headers.get("content-length")
        if length is not None and (not length.isascii() or not length.isdecimal() or len(length) > 10
                                   or int(length) > UPLOAD_LIMIT):
            raise SourceProblem(413, "upload_size", "Upload a file no larger than 8 MiB.")
        data = bytearray()
        try:
            async with asyncio.timeout(25):
                async for chunk in request.stream():
                    if len(chunk) > UPLOAD_LIMIT - len(data):
                        raise SourceProblem(413, "upload_size", "Upload a file no larger than 8 MiB.")
                    data.extend(chunk)
        except TimeoutError:
            raise SourceProblem(408, "upload_timeout", "Upload timed out.") from None
        return await work(request, "upload", unquote(name), bytes(data))

    @feishu.post("/feishu/authorize")
    async def start(request: Request, body: Consent):
        return await work(request, "oauth_start", body.purpose == "write", body.proposal_id)

    @feishu.get("/feishu/callback", include_in_schema=False)
    async def callback(request: Request, state: str = "", code: str = "", error: str = ""):
        try:
            if not getattr(request.state, "existing_profile", False) or len(state) != 43 or len(code) > 2048:
                raise SourceProblem(403, "oauth_denied", "The browser profile or OAuth state was not found.")
            await work(request, "oauth_complete", state, code, bool(error))
        except SourceProblem:
            return RedirectResponse("/?sources=1&oauth=denied", status_code=303,
                                    headers={"Referrer-Policy": "no-referrer"})
        return RedirectResponse("/?sources=1", status_code=303, headers={"Referrer-Policy": "no-referrer"})

    @feishu.post("/feishu/inspect")
    async def inspect(request: Request, body: Inspect):
        return await work(request, "inspect", body.url)

    @router.post("/preview")
    async def preview(request: Request, body: PreviewSelection):
        return await work(request, "preview", body.draft_id, body.sheet_id, body.purpose, body.mapping, body.reuse_source_id)

    @router.post("/connect")
    async def connect(request: Request, body: Selection):
        return await work(request, "connect", body.draft_id, body.sheet_id, body.purpose, body.mapping)

    @router.post("/connect-batch")
    async def connect_batch(request: Request, body: BatchSelection):
        return await work(request, "connect_batch", body.draft_id,
                          [item.model_dump() for item in body.sheets], body.replace_source_ids)

    @router.post("/demo")
    async def demo(request: Request, body: Demo):
        return await work(request, "set_demo", body.enabled)

    @feishu.post("/feishu/propose")
    async def propose(request: Request, body: NewProposal):
        return await work(request, "propose", body.source_id, body.container_number, body.field, body.value)

    @feishu.get("/proposals/{proposal_id}")
    async def show_proposal(request: Request, proposal_id: Short):
        return await work(request, "proposal", proposal_id)

    @feishu.post("/proposals/{proposal_id}/decision")
    async def resolve_proposal(request: Request, proposal_id: Short, body: Decision):
        return await work(request, "decision", proposal_id, body.decision == "allow")

    if feishu_enabled:
        router.include_router(feishu)

    @router.post("/{source_id}/refresh")
    async def refresh(request: Request, source_id: Short):
        return await work(request, "refresh", source_id)

    @router.delete("/{source_id}", status_code=204)
    async def disconnect(request: Request, source_id: Short):
        await work(request, "disconnect", source_id)
        return Response(status_code=204)

    @router.post("/{source_id}/edit")
    async def edit(request: Request, source_id: Short, body: Edits):
        return await work(request, "edit", source_id, body.operations)

    @router.post("/{source_id}/filtered-download")
    async def filtered_download(request: Request, source_id: Short, body: Filter):
        result = await work(request, "filter_export", source_id, body.source_rows, body.format)
        return download_response(result, body.format, "filtered")

    @router.get("/{source_id}/download")
    async def download(request: Request, source_id: Short,
                       format: Annotated[FileKind, Query()] = "xlsx", original: bool = False):
        raw, kind, version = await work(request, "download", source_id, format, original)
        return download_response(raw, kind, version)

    return router
