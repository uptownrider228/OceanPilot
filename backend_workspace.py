"""Read-only workspace adapters for the local OceanPilot UI."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import os
from pathlib import Path
import re
from threading import BoundedSemaphore, Lock
from typing import Annotated, Literal

from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field

from agent_loop import GroundedObservation, TurnResult, _credentials, _redactor
from agent_tools import LogisticsToolSession, SCHEDULE_TOOL
from backend_payloads import EtaHistoryBlock, ResponseBlock, project_blocks
from feishu_client import FeishuCliReader, FeishuError
from internal_logistics import lookup_key, read_feishu_sheet
from safecube_client import SANDBOX_NUMBERS, SafecubeClient, SafecubeError
from schedule_monitor import EtaHistory, ScheduleHistoryError
from shipment_integration import SandboxMappingError, load_sandbox_mapping

_ENV_FILE = Path(__file__).with_name(".env")
_CONTAINER = re.compile(r"[A-Z]{4}[0-9]{7}")
_MAX_ROWS = 5_000
_HEADERS = {
    "container_number": ("集装箱号（手填）", "集装箱号"),
    "store": ("目的门店",),
    "carrier": ("船公司",),
    "vessel": ("船名",),
    "voyage_number": ("航次号",),
    "pol": ("起运港",),
    "pod": ("卸货港",),
    "transport_status": ("运输状态",),
    "eta": ("最新预计到港时间",),
    "data_updated_at": ("承运人数据更新时间",),
    "note": ("最近查询结果",),
}
_SHEET_ERRORS = {"#N/A", "#REF!", "#VALUE!", "#NAME?", "#DIV/0!", "#NUM!", "#NULL!", "#ERROR!"}
SourceId = Literal["shared_ledger", "personal_tracker", "excel_upload", "safecube"]
ScopeStatus = Literal["connected", "not_connected", "error"]
SourceStatus = Literal["connected", "configured", "not_connected", "not_available", "error"]


class WorkspaceError(Exception):
    """Only fixed, browser-safe messages reach the HTTP layer."""

    def __init__(self, status, code, message):
        self.status, self.code, self.message = status, code, message


class WorkspaceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    container_number: Annotated[str, Field(strict=True, min_length=1, max_length=20, pattern=r"^[A-Za-z0-9]+$")]
    scope: Literal["personal", "sandbox"]


class MonitoringSelection(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    container_numbers: Annotated[list[Annotated[str, Field(strict=True, max_length=20)]], Field(max_length=250)]


class SourceState(BaseModel):
    id: SourceId
    status: SourceStatus
    detail: str
    checked_at: str | None = None


class SourcesView(BaseModel):
    sources: list[SourceState]


class ShipmentRow(BaseModel):
    container_number: str
    store: str | None = None
    carrier: str | None = None
    vessel: str | None = None
    voyage_number: str | None = None
    pol: str | None = None
    pod: str | None = None
    transport_status: str | None = None
    eta: str | None = None
    data_updated_at: str | None = None
    sandbox_query_number: str | None = None
    transport_data_environment: Literal["sandbox", "unverified"] = "unverified"
    multiple_movements: bool = False
    has_conflict: bool = False


class ShipmentsView(BaseModel):
    status: ScopeStatus
    detail: str
    shipments: list[ShipmentRow] = Field(default_factory=list)
    checked_at: str | None = None


class TrackingView(BaseModel):
    status: Literal["ok", "no_data"]
    blocks: list[ResponseBlock]
    safecube_requests: int


class MonitoringTarget(BaseModel):
    container_number: str
    sandbox_query_number: str | None = None
    history: EtaHistoryBlock | None = None


class MonitoringView(BaseModel):
    status: ScopeStatus
    detail: str
    monitor_running: Literal[False] = False
    targets: list[MonitoringTarget] = Field(default_factory=list)


class _TrackerReader(FeishuCliReader):
    """Cap interactive tracker reads before the inherited grid adapter batches rows."""

    def _run(self, command, *args, **kwargs):
        data = super()._run(command, *args, **kwargs)
        if command == "+workbook-info":
            for sheet in data.get("sheets", []):
                if sheet.get("sheet_name") != self._sheet_name:
                    continue
                if (sheet.get("is_hidden") is True or (type(sheet.get("row_count")) is int and
                        sheet["row_count"] > _MAX_ROWS)):
                    raise FeishuError("The personal tab is hidden or exceeds the interactive tracker limit.")
        return data


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _cell(value):
    if not isinstance(value, str):
        return None  # Dates in this tracked sheet are text; don't infer numeric date serials.
    value = value.strip()
    return value[:180] if value and value.upper() not in _SHEET_ERRORS else None


def _shipment_rows(grid, mapping, redact):
    """Use observed headers. Ambiguous duplicates and non-container rows stay out of personal scope."""
    if not grid.rows or grid.rows[0][0] != 1:
        raise FeishuError("The tracker needs its column headers on the first row.")
    names = [lookup_key(value) for value in grid.rows[0][1]]
    if "sku" in names:
        raise FeishuError("This looks like a By SKU sheet, not a personal tracker.")
    columns = {}
    for key, aliases in _HEADERS.items():
        indices = [index for index, value in enumerate(names)
                   if value and value in {lookup_key(name) for name in aliases}]
        if len(indices) > 1 or (key == "container_number" and not indices):
            raise FeishuError("The tracker has a missing or ambiguous column.")
        if indices:
            columns[key] = indices[0]
    rows, duplicates, invalid = {}, set(), 0
    for _, values in grid.rows[1:]:
        original = values[columns["container_number"]] if len(values) > columns["container_number"] else None
        if original is None or original == "":
            continue
        number = lookup_key(original).upper()
        if (not _CONTAINER.fullmatch(number) and number not in SANDBOX_NUMBERS) or redact(number) != number:
            invalid += 1
            continue
        if number in rows:
            duplicates.add(number)
            continue
        fields = {key: redact(_cell(values[index])) for key, index in columns.items()
                  if key != "container_number" and index < len(values)}
        note = fields.pop("note", None) or ""
        rows[number] = ShipmentRow(container_number=number, sandbox_query_number=mapping.get(lookup_key(number)),
                                   transport_data_environment=("sandbox" if "sandbox" in note.lower() or
                                                               "沙盒" in note else "unverified"), **fields)
    return [row for number, row in rows.items() if number not in duplicates], invalid + len(duplicates)


class WorkspaceService:
    def __init__(self, *, config=None, personal_reader=_TrackerReader, shared_reader=read_feishu_sheet,
                 mapping_loader=load_sandbox_mapping, history=None, tools_factory=None,
                 safecube_factory=SafecubeClient.from_env, allow_legacy_binding=None):
        cfg = dotenv_values(_ENV_FILE, interpolate=False) if config is None else config
        get = lambda key: (os.environ.get(key) or cfg.get(key) or "").strip()
        # Explicit legacy config is for diagnostics and injected fixtures, never for a dynamic workspace.
        from feature_flags import feishu_integration_enabled
        legacy = (config is not None or feishu_integration_enabled()) if allow_legacy_binding is None else allow_legacy_binding
        binding = get if legacy else lambda _: ""
        self._personal_token = binding("FEISHU_CONTAINER_SPREADSHEET_TOKEN")
        self._personal_sheet = binding("FEISHU_CONTAINER_SHEET_NAME")
        self._shared_token = binding("FEISHU_SPREADSHEET_TOKEN")
        self._shared_sheet = binding("FEISHU_SHEET_NAME") or "模拟出口台账"
        self._safecube_configured = bool(cfg.get("SAFECUBE_API_KEY"))
        self._personal_reader = personal_reader
        self._shared_reader = shared_reader
        self._mapping_loader = mapping_loader
        self._history = history if history is not None else EtaHistory()
        self._tools_factory = tools_factory or (lambda: LogisticsToolSession(history=self._history))
        self._safecube_factory = safecube_factory
        self._clean = _redactor(sorted(_credentials(), key=len, reverse=True))
        self._pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="oceanpilot-workspace")
        self._slots = BoundedSemaphore(4)
        self._lock = Lock()
        self._states = {
            "shared_ledger": SourceState(id="shared_ledger",
                                         status="configured" if self._shared_token else "not_connected",
                                         detail="By SKU · Read-only Feishu data for store, contract and product queries."),
            "personal_tracker": SourceState(id="personal_tracker",
                                             status="configured" if self._has_tracker() else "not_connected",
                                             detail="By Container · Requires its own explicit workbook and tab binding."),
            "excel_upload": SourceState(id="excel_upload", status="not_available",
                                        detail="Excel upload is not enabled in this local demo."),
            "safecube": SourceState(id="safecube",
                                    status="configured" if self._safecube_configured else "not_connected",
                                    detail="Container Tracking Sandbox · No live production vessel access."),
        }

    def _has_tracker(self):
        return bool(self._personal_token and self._personal_sheet)

    def close(self):
        self._pool.shutdown(wait=False, cancel_futures=True)

    async def run(self, function, *args):
        if not self._slots.acquire(blocking=False):
            raise WorkspaceError(429, "workspace_busy", "The workspace is busy. Try again shortly.")
        try:
            future = self._pool.submit(function, *args)
        except RuntimeError:
            self._slots.release()
            raise WorkspaceError(503, "workspace_unavailable", "The local workspace is shutting down.") from None
        future.add_done_callback(lambda _: self._slots.release())
        try:
            return await asyncio.wait_for(asyncio.wrap_future(future), timeout=100)
        except TimeoutError:
            raise WorkspaceError(504, "workspace_timeout", "The workspace request timed out. Try again later.") from None

    def _state(self, key, status, detail):
        view = SourceState(id=key, status=status, detail=detail, checked_at=_now())
        with self._lock:
            self._states[key] = view
        return view

    def sources(self):
        with self._lock:
            return SourcesView(sources=list(self._states.values()))

    def _safecube_state(self, success):
        if success:
            self._state("safecube", "connected", "A real Sandbox request succeeded. Results are simulated.")
        else:
            self._state("safecube", "error", "The latest Sandbox request did not succeed. Check access and quota.")

    def note_chat(self, blocks, safecube_requests):
        if any(getattr(block, "provenance", None) is not None and
               block.provenance.environment == "ledger" for block in blocks):
            self._state("shared_ledger", "connected", "By SKU · Shared Feishu ledger read successfully.")
        if safecube_requests and any(getattr(block, "type", None) == "container" and
                                     block.provenance.environment == "sandbox" and
                                     block.data_status in {"ok", "no_data"} for block in blocks):
            self._safecube_state(True)

    def check_sources(self):
        if self._shared_token:
            try:
                self._shared_reader()
            except FeishuError:
                self._state("shared_ledger", "error", "Shared ledger check failed. Check Feishu CLI access and tab configuration.")
            else:
                self._state("shared_ledger", "connected", "By SKU · Shared Feishu ledger read successfully.")
        self.shipments()
        if self._safecube_configured:
            try:
                with self._safecube_factory() as client:
                    client.get_shipment(SANDBOX_NUMBERS[0])
            except SafecubeError:
                self._safecube_state(False)
            else:
                self._safecube_state(True)
        return self.sources()

    def shipments(self):
        def view(status, detail, rows=None):
            source = self._state("personal_tracker", status, detail)
            return ShipmentsView(status=status, detail=detail, shipments=rows or [], checked_at=source.checked_at)

        if not self._has_tracker():
            return view("not_connected", "Personal tracker is not connected. The shared ledger is not used as a fallback.")
        if (self._personal_token == self._shared_token and
                lookup_key(self._personal_sheet) == lookup_key(self._shared_sheet)):
            return view("error", "The personal binding points to the shared By SKU tab. No personal rows were loaded.")
        try:
            grid = self._personal_reader(self._personal_token, self._personal_sheet).read_grid()
            if lookup_key(grid.sheet_name) != lookup_key(self._personal_sheet) or len(grid.rows) > _MAX_ROWS:
                raise FeishuError("The tracker scope could not be verified.")
            try:
                mapping = self._mapping_loader()
            except SandboxMappingError:
                mapping = None
            rows, skipped = _shipment_rows(grid, mapping or {}, self._clean)
        except FeishuError:
            return view("error", "Personal tracker could not be read. Check Feishu permissions and the By Container headers.")
        detail = "By Container · Read-only Feishu tracker. Saved transport fields are not a fresh Safecube check."
        if skipped:
            detail += f" Excluded {skipped} invalid or duplicated container entries."
        if mapping is None:
            detail += " The Sandbox mapping could not be read."
        return view("connected", detail, rows)

    @staticmethod
    def _sandbox(number):
        normalized = number.upper()
        if normalized not in SANDBOX_NUMBERS:
            raise WorkspaceError(422, "sandbox_number_not_allowed", "Enter an official Safecube Sandbox test number.")
        return normalized

    def _selection(self, request):
        if request.scope == "sandbox":
            sandbox = self._sandbox(request.container_number)
            return sandbox, sandbox
        inventory = self.shipments()
        if inventory.status != "connected":
            raise WorkspaceError(503, "personal_tracker_unavailable", inventory.detail)
        number = request.container_number.upper()
        row = next((item for item in inventory.shipments if item.container_number == number), None)
        if row is None:
            raise WorkspaceError(404, "container_not_in_personal_tracker",
                                 "The container is not in the explicitly bound personal tracker.")
        if row.sandbox_query_number is None:
            raise WorkspaceError(422, "sandbox_mapping_missing", "This personal container has no current Sandbox mapping.")
        return row.container_number, row.sandbox_query_number

    def _project(self, observations, stats):
        turn = TurnResult(text="", model_id="", status="ok", elapsed_ms=0, calls=(), usage=None,
                          llm_requests=0, tool_io=stats, observations=tuple(observations))
        return project_blocks(turn)[1:]  # This direct, non-LLM lookup has no assistant text.

    def tracking(self, request, monitor=False):
        number, sandbox = self._selection(request)
        tools = self._tools_factory()
        result = tools.execute("track_container", sandbox)
        if result.get("data_status") not in {"ok", "no_data"}:
            self._safecube_state(False)
            status = 504 if result.get("kind") == "timeout" else 502
            raise WorkspaceError(status, "safecube_fetch_failed",
                                 "Safecube Sandbox did not return a usable response. No transport data was substituted.")
        self._safecube_state(True)
        args = {"container_number": number}
        observations = [GroundedObservation("track_container", args,
                                            {**result, "requested_number": number},
                                            self._clean(tools.response_metadata("track_container", result)))]
        if monitor:
            history = tools.execute(SCHEDULE_TOOL, sandbox)  # Hits the same snapshot; records once.
            if history.get("data_status") == "error":
                raise WorkspaceError(502, "eta_history_unavailable", "The Sandbox check ran, but ETA history was not saved.")
            observations.append(GroundedObservation(SCHEDULE_TOOL, args, {**history, "requested_number": number}, {}))
        observations = [GroundedObservation(obs.tool, obs.arguments, self._clean(obs.result), obs.metadata)
                        for obs in observations]
        stats = tools.stats()
        return TrackingView(status=result["data_status"], blocks=self._project(observations, stats),
                            safecube_requests=stats.safecube_requests)

    def monitoring_rows(self, inventory):
        return inventory.shipments

    def monitoring(self, sandbox_number=None):
        if sandbox_number is not None:
            sandbox = self._sandbox(sandbox_number)
            state, detail = "connected", "History of the selected Sandbox test number, not a personal subscription."
            targets = [(sandbox, sandbox)]
        else:
            inventory = self.shipments()
            state, detail = inventory.status, inventory.detail
            targets = [(row.container_number, row.sandbox_query_number) for row in self.monitoring_rows(inventory)]
            if state == "connected":
                detail = "Scope comes only from the personal tracker. This app has not started background polling."
        data, cache = [], {}
        try:
            for number, sandbox in targets:
                block = None
                if sandbox:
                    if sandbox not in cache:
                        cache[sandbox] = self._history.changes(sandbox)
                    result = {**cache[sandbox], "requested_number": number, "sandbox_query_number": sandbox}
                    observation = GroundedObservation(SCHEDULE_TOOL, {"container_number": number},
                                                      self._clean(result), {})
                    projected = self._project([observation], None)[0]
                    block = projected.model_copy(update={"query_mode": "local_history"})
                data.append(MonitoringTarget(container_number=number, sandbox_query_number=sandbox, history=block))
        except ScheduleHistoryError:
            raise WorkspaceError(503, "eta_history_unavailable", "Local Sandbox ETA history could not be read.") from None
        return MonitoringView(status=state, detail=detail, targets=data)
