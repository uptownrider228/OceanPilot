"""HTTP 结构化输出：只对白名单工具证据做有界、类型化投影。"""

from dataclasses import replace
from datetime import datetime
from math import isfinite
import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from agent_loop import TurnResult
from agent_tools import ETA_HISTORY_TOOL, INVENTORY_ITEMS_TOOL, SCHEDULE_TOOL, SUMMARY_TOOL, TRACK_INVENTORY_TOOL, VESSEL_TOOL
from data_query import PRODUCT_DETAIL_FIELDS, QUERY_FIELDS


_MAX_BLOCKS = 48
_MAX_ITEMS = 18
_MAX_EVENTS = 24
_MAX_HISTORY = 10
_MAX_ROUTE_POINTS = 1024
_MAX_ROUTE_SEGMENTS = 32
_LEDGER_LOOKUPS = {"query_by_store", "query_by_contract", "query_by_sku", "query_by_container", INVENTORY_ITEMS_TOOL}
_JOIN = {"track_store_shipments", "track_contract_shipments", TRACK_INVENTORY_TOOL}
_SENSITIVE = re.compile(r"(?i)\b(?:sk-[\w.-]{8,}|bearer\s+[\w.-]{8,})")


class _View(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Provenance(_View):
    source: Literal["Uploaded spreadsheets", "Feishu Sheets", "XLSX upload", "CSV upload", "Sandbox demo dataset", "Safecube Sandbox"]
    environment: Literal["ledger", "sandbox"]
    simulated: bool
    fetched_at: str | None = None
    data_updated_at: str | None = None


class TextBlock(_View):
    type: Literal["text"] = "text"
    text: str


class _FactBlock(_View):
    tool: str
    provenance: Provenance
    data_status: str


class ProductRow(_View):
    sku: str | None = None
    product_name: str | None = None
    quantity: int | float | None = None
    quantity_unit: str | None = None
    contract_number: str | None = None
    invoice_number: str | None = None
    contract_or_invoice_number: str | None = None
    loading_number: str | None = None
    store: str | None = None
    ledger_container_number: str | None = None


_COLUMNS = tuple(ProductRow.model_fields)


class ProductsBlock(_FactBlock):
    type: Literal["products"] = "products"
    columns: tuple[str, ...] = _COLUMNS
    rows: list[ProductRow]
    matched_rows: int | None = None
    offset: int = 0
    next_offset: int | None = None
    truncated: bool = False
    source_references: list["SheetReference | None"] = Field(default_factory=list)


class SheetReference(_View):
    file: str | None = None
    sheet: str | None = None
    row: int | None = None


class RecordRow(_View):
    values: list[str | int | float | None]
    source_reference: SheetReference | None = None


class ContainerOrigin(_View):
    file: str | None = None
    sheet: str | None = None
    rows: str  # exact spreadsheet row ranges, e.g. 2–80, 84


class ContainerEvidence(_View):
    conflicts: dict[str, list[str | int | float]]
    origins: list[ContainerOrigin]
    ambiguous_voyages: list[str]


class RecordsBlock(_FactBlock):
    type: Literal["records"] = "records"
    columns: list[str]
    rows: list[RecordRow]
    grain: Literal["source_row", "container"] = "source_row"
    container_evidence: dict[str, ContainerEvidence] = Field(default_factory=dict)
    matched_rows: int | None = None
    offset: int = 0
    truncated: bool = False


class ConflictRow(_View):
    status: Literal["conflict", "field_mismatch", "ambiguous", "filled"]
    field: str
    contract_number: str | None = None
    loading_number: str | None = None
    ledger_value: str | int | float | None = None
    tracker_value: str | int | float | None = None
    ledger: SheetReference | None = None
    tracker: SheetReference | None = None


class ConflictsBlock(_FactBlock):
    type: Literal["conflicts"] = "conflicts"
    rows: list[ConflictRow]
    total: int | None = None
    truncated: bool = False


class Location(_View):
    name: str | None = None
    unlocode: str | None = None
    country_code: str | None = None
    timezone: str | None = None


class Carrier(_View):
    name: str | None = None
    scac: str | None = None


class Vessel(_View):
    name: str | None = None
    imo: str | None = None
    mmsi: str | None = None
    voyage_number: str | None = None
    call_sign: str | None = None
    flag: str | None = None


class EtaValue(_View):
    time: str
    source: str | None = None
    definition: str | None = None


class _ShipmentBlock(_FactBlock):
    requested_number: str | None = None
    sandbox_query_number: str | None = None
    container_number: str | None = None


class ContainerBlock(_ShipmentBlock):
    type: Literal["container"] = "container"
    transport_status: str | None = None
    carrier: Carrier | None = None
    pol: Location | None = None
    pod: Location | None = None
    eta: EtaValue | None = None
    vessel: Vessel | None = None
    no_data_reason: str | None = None


class TimelineEvent(_View):
    event_code: str | None = None
    description: str | None = None
    event_at: str | None = None
    time_kind: Literal["actual", "estimated", "unknown"] = "unknown"
    voyage_number: str | None = None
    location: Location | None = None
    vessel: Vessel | None = None


class TimelineBlock(_ShipmentBlock):
    type: Literal["timeline"] = "timeline"
    events: list[TimelineEvent]
    event_count: int | None = None
    truncated: bool = False


class Position(_View):
    latitude: Annotated[float, Field(ge=-90, le=90)]
    longitude: Annotated[float, Field(ge=-180, le=180)]
    updated_at: str | None = None
    source: Literal["safecube_ais", "carrier_shipment", "safecube_shipment_route"]


class RouteSegment(_View):
    route_type: str | None = None
    # None preserves an invalid or missing point as a break, never an invented coordinate.
    path: list[Position | None]


class AisBlock(_ShipmentBlock):
    type: Literal["ais"] = "ais"
    ais_status: str | None = None
    ais_data_status: str | None = None
    ais_position: Position | None = None
    container_position: Position | None = None
    vessel: Vessel | None = None
    vessel_role: str | None = None
    route_segments: list[RouteSegment]
    route_kind: Literal["reference_shipment_route"] = "reference_shipment_route"
    route_truncated: bool = False


class EtaObservation(_View):
    query_number: str | None = None
    queried_at: str | None = None
    data_updated_at: str | None = None
    data_status: str | None = None
    pod_unlocode: str | None = None
    pinned_stage: int | None = None
    eta: EtaValue | None = None
    no_data_reason: str | None = None


class EtaComparison(_View):
    status: Literal["earlier", "delayed", "unchanged", "not_comparable", "insufficient_history"]
    reason: str | None = None
    delta_seconds: int | str | None = None
    delta_microseconds: int | None = None


class EtaHistoryBlock(_ShipmentBlock):
    type: Literal["eta_history"] = "eta_history"
    query_mode: Literal["local_history", "live_comparison"]
    observation_count: int | None = None
    latest: EtaObservation | None = None
    previous: EtaObservation | None = None
    history: list[EtaObservation]
    comparison: EtaComparison | None = None
    truncated: bool = False


class LedgerSummaryBlock(_FactBlock):
    type: Literal["ledger_summary"] = "ledger_summary"
    stores: list[str] | None = None
    store_count: int | None = None
    contract_count: int | None = None
    unique_container_count: int | None = None
    unique_sku_count: int | None = None
    ledger_row_count: int | None = None
    stores_truncated: bool | None = None


ResponseBlock = Annotated[
    TextBlock | ProductsBlock | ContainerBlock | TimelineBlock | AisBlock | EtaHistoryBlock | LedgerSummaryBlock
    | RecordsBlock | ConflictsBlock,
    Field(discriminator="type"),
]


def _data(value):
    return value if isinstance(value, dict) else {}


def _list(value):
    return value if isinstance(value, (list, tuple)) else ()


def _text(value, limit=280):
    return _SENSITIVE.sub("[redacted]", value.strip())[:limit] if isinstance(value, str) and value.strip() else None


def _stamp(value):
    if not isinstance(value, str) or len(value) > 64 or ("T" not in value and " " not in value):
        return None
    try:
        datetime.fromisoformat(value)
    except (ValueError, OverflowError):
        return None
    return value   # Retain original offset; don't infer or rewrite timezone.


def _count(value):
    return value if type(value) is int and 0 <= value <= 9_007_199_254_740_991 else None


def _signed_int(value):
    return value if type(value) is int and abs(value) <= 9_007_199_254_740_991 else None


def _number(value):
    if type(value) is float and isfinite(value) or _signed_int(value) is not None:
        return value
    return None


def _scalar(value):
    return _text(value) if isinstance(value, str) else _number(value)


def _sheet_reference(raw):
    origin = _data(raw)
    # Expose a spreadsheet label, not a storage path, ID or other source metadata.
    file = origin.get("file")
    filename = _text(re.split(r"[/\\]", file)[-1]) if isinstance(file, str) else None
    sheet = _text(origin.get("sheet"))
    row = _count(origin.get("row")) or None
    return SheetReference(file=filename, sheet=sheet, row=row) if filename or sheet or row else None


def _read_named(model_class, value):
    data = _data(value)
    fields = {key: _text(data.get(key)) for key in model_class.model_fields}
    return model_class(**fields) if any(fields.values()) else None


def _eta(value):
    d = _data(value)
    when = _stamp(d.get("time"))
    return EtaValue(time=when, source=_text(d.get("source")), definition=_text(d.get("definition"))) if when else None


def _position(value, source):
    data = _data(value)
    lat, lng = _number(data.get("latitude")), _number(data.get("longitude"))
    if data.get("source") != source or lat is None or lng is None or not (-90 <= lat <= 90 and -180 <= lng <= 180):
        return None
    return Position(latitude=lat, longitude=lng, updated_at=_stamp(data.get("updated_at")), source=source)


_LEDGER_SOURCE_NAMES = ("Uploaded spreadsheets", "Feishu Sheets", "XLSX upload", "CSV upload", "Sandbox demo dataset")


def _source(is_sandbox, value=None, *, ledger_fetched_at=None, ledger_name="Feishu Sheets"):
    metadata = _data(value)
    if is_sandbox:
        return Provenance(source="Safecube Sandbox", environment="sandbox", simulated=True,
                          fetched_at=_stamp(metadata.get("fetched_at")),
                          data_updated_at=_stamp(metadata.get("data_updated_at")))
    return Provenance(source=ledger_name, environment="ledger", simulated=ledger_name == "Sandbox demo dataset",
                      fetched_at=_stamp(ledger_fetched_at))


def _product_block(turn, obs, d, source, *, sparse_columns=False):
    start = turn.item_offset
    raw_offset = _count(d.get("item_offset")) or 0
    relative = start - raw_offset
    candidates = _list(d.get("items"))
    if relative < 0 or not candidates:
        return None
    rows, references = [], []
    selected = candidates[relative:relative + min(turn.item_limit, _MAX_ITEMS)]
    for raw in selected:
        if not isinstance(raw, dict):
            continue
        fields = {key: _number(raw.get(key)) if key == "quantity" else _text(raw.get(key)) for key in _COLUMNS}
        if any(value is not None for value in fields.values()):
            rows.append(ProductRow(**fields))
            references.append(_sheet_reference(raw.get("source_ref")))
    if not rows:
        return None
    total = _count(d.get("matched_item_rows"))
    has_more = start + len(selected) < total if total is not None else d.get("items_truncated") is True
    optional = {"invoice_number", "contract_or_invoice_number", "loading_number"}
    columns = tuple(key for key in _COLUMNS
                    if (not sparse_columns and key not in optional)
                    or any(getattr(row, key) is not None for row in rows))
    return ProductsBlock(tool=obs.tool, provenance=source, data_status=d["data_status"], rows=rows, columns=columns, offset=start,
                         matched_rows=total, next_offset=start + len(selected) if has_more else None,
                         truncated=has_more, source_references=references if any(references) else [])


def _canonical_source(data):
    value = data.get("business_source")
    return _source(False, ledger_name=value if value in _LEDGER_SOURCE_NAMES else "Uploaded spreadsheets")


def _row_ranges(numbers):
    ranges = []
    for n in sorted(set(numbers)):
        if ranges and n == ranges[-1][1] + 1:
            ranges[-1][1] = n
        else:
            ranges.append([n, n])
    return ", ".join(str(a) if a == b else f"{a}–{b}" for a, b in ranges)


def _record_block(name, data, source):
    columns = list(dict.fromkeys(key for key in _list(data.get("projection"))
                                if isinstance(key, str) and key in QUERY_FIELDS))[:16]
    if not columns:
        return None
    records = _list(data.get("records"))
    rows = [RecordRow(values=[_scalar(record.get(key)) for key in columns],
                      source_reference=_sheet_reference(record.get("source_ref")))
            for record in records[:_MAX_ITEMS] if isinstance(record, dict)]
    if not rows:
        return None
    grain = "container" if data.get("grain") == "container" else "source_row"
    evidence = {}
    if grain == "container":
        for record in records[:_MAX_ITEMS]:
            origins = []
            for origin in record["origins"]:
                ref = _sheet_reference(origin)
                if ref:
                    origins.append(ContainerOrigin(file=ref.file, sheet=ref.sheet, rows=_row_ranges(origin["rows"])))
            evidence[record["container_number"]] = ContainerEvidence(
                conflicts=record["conflicts"], origins=origins, ambiguous_voyages=record["ambiguous_voyages"])
    return RecordsBlock(tool=name, provenance=source, data_status=data["data_status"], columns=columns, rows=rows,
                        grain=grain, container_evidence=evidence,
                        matched_rows=_count(data.get("matched_rows")), offset=_count(data.get("offset")) or 0,
                        truncated=len(records) > _MAX_ITEMS or _count(data.get("next_offset")) is not None)


def _conflicts_block(name, data, source):
    issues = _list(data.get("issues"))
    allowed_fields = frozenset(QUERY_FIELDS) | {"vessel", "pol", "pod"}
    rows = []
    for value in issues[:_MAX_ITEMS]:
        item = _data(value)
        status, field = item.get("status"), item.get("field")
        if status not in ("conflict", "field_mismatch", "ambiguous", "filled") or not (
                isinstance(field, str) and field in allowed_fields):
            continue
        rows.append(ConflictRow(status=status, field=field, contract_number=_text(item.get("contract_number")),
                                loading_number=_text(item.get("loading_number")),
                                ledger_value=_scalar(item.get("ledger_value")), tracker_value=_scalar(item.get("tracker_value")),
                                ledger=_sheet_reference(item.get("ledger")), tracker=_sheet_reference(item.get("tracker"))))
    if rows:
        return ConflictsBlock(tool=name, provenance=source, data_status=data["data_status"], rows=rows,
                              total=_count(data.get("issues_total")),
                              truncated=len(issues) > _MAX_ITEMS or data.get("truncated") is True)
    return None


def _shipment_keys(d, *, requested=None, sandbox_number=None):
    return {"requested_number": _text(requested or d.get("requested_number")),
            "sandbox_query_number": _text(sandbox_number or d.get("sandbox_query_number")),
            "container_number": _text(d.get("container_number") or d.get("api_container_number"))}


def _transport_blocks(obs, datum, side, identity, hidden):
    source = _source(True, {"fetched_at": side.get("fetched_at") or datum.get("fetched_at"),
                            "data_updated_at": side.get("data_updated_at") or datum.get("carrier_updated_at")})
    core = {"tool": obs.tool, "provenance": source, "data_status": _text(datum.get("data_status")) or "unknown",
            **identity}
    vessel = _read_named(Vessel, side.get("vessel") or datum.get("vessel")) if "vessel" not in hidden else None
    yield ContainerBlock(**core, transport_status=_text(datum.get("transport_status")) if "status" not in hidden else None,
                         carrier=_read_named(Carrier, datum.get("carrier")),
                         pol=_read_named(Location, datum.get("pol")), pod=_read_named(Location, datum.get("pod")),
                         eta=_eta(datum.get("eta")) if "eta" not in hidden else None, vessel=vessel,
                         no_data_reason=_text(datum.get("no_data_reason")))
    events = _list(datum.get("events"))
    if events and "timeline" not in hidden:
        projected = []
        for value in events[:_MAX_EVENTS]:
            item = _data(value)
            if not item:
                continue
            kind = item.get("time_kind")
            projected.append(TimelineEvent(event_code=_text(item.get("event_code")),
                                           description=_text(item.get("description")),
                                           event_at=_stamp(item.get("event_at")),
                                           time_kind=kind if kind in ("actual", "estimated") else "unknown",
                                           voyage_number=_text(item.get("voyage_number")) if "vessel" not in hidden else None,
                                           location=_read_named(Location, item.get("location")),
                                           vessel=_read_named(Vessel, item.get("vessel")) if "vessel" not in hidden else None))
        if projected:
            count = _count(datum.get("event_count"))
            yield TimelineBlock(**core, events=projected, event_count=count,
                                truncated=bool(datum.get("events_truncated") is True or
                                               len(events) > _MAX_EVENTS or (count is not None and count > len(projected))))
    if "vessel" in hidden:
        return
    ais_status = _text(side.get("ais_status") or datum.get("ais_status"))
    position = _position(side.get("ais_position") or datum.get("ais_position"), "safecube_ais") if ais_status == "OK" else None
    container = _position(side.get("container_position") or datum.get("container_position"), "carrier_shipment")
    raw_segments, routes, remaining = _list(side.get("route_segments")), [], _MAX_ROUTE_POINTS
    truncated = side.get("route_truncated") is True or len(raw_segments) > _MAX_ROUTE_SEGMENTS
    for raw_segment in raw_segments[:_MAX_ROUTE_SEGMENTS]:
        item = _data(raw_segment)
        path = _list(item.get("path"))
        size = len(path)
        if size > remaining:
            truncated = True
        selected = path[:remaining]
        points = [_position(raw_point, "safecube_shipment_route") for raw_point in selected]
        if any(point is not None for point in points):
            routes.append(RouteSegment(route_type=_text(item.get("route_type")), path=points))
        remaining -= len(selected)
        if not remaining:
            if len(raw_segments) > len(routes):
                truncated = True
            break
    if ais_status or position or container or routes:
        yield AisBlock(**core, vessel=vessel, vessel_role=_text(side.get("vessel_role") or datum.get("vessel_role")),
                       ais_status=ais_status, ais_data_status=_text(side.get("ais_data_status") or datum.get("ais_data_status")),
                       ais_position=position, container_position=container, route_segments=routes,
                       route_truncated=truncated)


def _eta_observation(value):
    d = _data(value)
    if not d:
        return None
    return EtaObservation(query_number=_text(d.get("query_number")),
                          queried_at=_stamp(d.get("queried_at")), data_updated_at=_stamp(d.get("data_updated_at")),
                          data_status=_text(d.get("data_status")), pod_unlocode=_text(d.get("pod_unlocode")),
                          pinned_stage=_count(d.get("pinned_stage")), eta=_eta(d.get("eta")),
                          no_data_reason=_text(d.get("no_data_reason")))


def _history_block(name, datum):
    state = _text(datum.get("data_status")) or "unknown"
    stale = state in ("current_fetch_failed", "current_not_recorded", "current_not_latest")
    latest = None if stale else _eta_observation(datum.get("latest"))
    previous = None if stale else _eta_observation(datum.get("previous"))
    history = [item for v in _list(datum.get("history"))[:_MAX_HISTORY] if (item := _eta_observation(v))]
    comp, c = _data(datum.get("comparison")), None
    status = comp.get("status")
    if not stale and name == SCHEDULE_TOOL and status in ("earlier", "delayed", "unchanged", "not_comparable", "insufficient_history"):
        seconds, micros = None, None
        if status in ("earlier", "delayed", "unchanged"):
            orig = comp.get("delta_seconds")
            seconds = (orig if isinstance(orig, str) and re.fullmatch(r"-?\d{1,12}\.\d{1,6}", orig)
                       else _signed_int(orig))
            micros = _signed_int(comp.get("delta_microseconds"))
        c = EtaComparison(status=status, reason=_text(comp.get("reason")), delta_seconds=seconds,
                          delta_microseconds=micros)
    count = _count(datum.get("observation_count"))
    return EtaHistoryBlock(tool=name, data_status=state, **_shipment_keys(datum),
                           provenance=_source(True, {"fetched_at": latest.queried_at if latest else None,
                                                     "data_updated_at": latest.data_updated_at if latest else None}),
                           query_mode="local_history" if name == ETA_HISTORY_TOOL else "live_comparison",
                           observation_count=count, latest=latest, previous=previous, history=history,
                           comparison=c, truncated=count is not None and count > len(history))


def _summary_block(d, source, summary_fields):
    fields = summary_fields or {"stores", "contracts", "containers", "skus", "rows"}
    stores = [_text(s, 120) for s in _list(d.get("stores"))[:100]]
    return LedgerSummaryBlock(tool=SUMMARY_TOOL, provenance=source, data_status=d["data_status"],
                              stores=[s for s in stores if s] if "stores" in fields else None,
                              store_count=_count(d.get("store_count")) if "stores" in fields else None,
                              stores_truncated=d.get("stores_truncated") is True if "stores" in fields else None,
                              contract_count=_count(d.get("contract_count")) if "contracts" in fields else None,
                              unique_container_count=_count(d.get("unique_container_count")) if "containers" in fields else None,
                              unique_sku_count=_count(d.get("unique_sku_count")) if "skus" in fields else None,
                              ledger_row_count=_count(d.get("ledger_row_count")) if "rows" in fields else None)


def project_blocks(turn: TurnResult) -> list[ResponseBlock]:
    """Project only the approved evidence views in a native dialogue turn.

    None means a legacy workspace or CLI caller; an empty plan means text
    only. Never infer a component from answer text or unapproved results.
    """
    blocks: list[ResponseBlock] = [TextBlock(text=_text(turn.text, 32_000) or "")]
    plan = getattr(turn, "presentation", None)
    if plan == ():
        return blocks
    approved = {}
    for view in plan or ():
        approved.setdefault(view.evidence_id, set()).update(view.block_types)
    hidden = turn.hidden_transport_fields if plan is None else frozenset()
    seen = {}

    def add(block, key):
        if chosen is not None and block.type not in chosen:
            return
        previous_index = seen.get(key)
        if previous_index is None:
            if len(blocks) < _MAX_BLOCKS:
                seen[key] = len(blocks)
                blocks.append(block)
        elif isinstance(block, ContainerBlock):
            prev = blocks[previous_index]
            values = {f: getattr(block, f) for f in ("transport_status", "carrier", "pol", "pod", "eta", "vessel",
                                                       "container_number", "no_data_reason")
                      if getattr(prev, f) is None and getattr(block, f) is not None}
            blocks[previous_index] = prev.model_copy(update=values)

    for observation in turn.observations:
        chosen = None if plan is None else approved.get(getattr(observation, "evidence_id", None), set())
        if chosen is not None and not chosen:
            continue
        name, d = observation.tool, observation.result
        side = _data(observation.metadata)
        raw_source = d.get("source")
        ledger_name = side.get("ledger_source") or d.get("ledger_source")
        if ledger_name not in _LEDGER_SOURCE_NAMES:
            ledger_name = raw_source if raw_source in _LEDGER_SOURCE_NAMES else "Feishu Sheets"
        ledger = _source(False, ledger_fetched_at=side.get("ledger_fetched_at"), ledger_name=ledger_name)
        shipments = _data(side.get("shipments"))
        if name == "query_records" and d.get("data_status") == "ok":
            source = _canonical_source(d)
            canonical = {
                "store_name": "store", "store": "store", "unit": "quantity_unit",
                "container_number": "ledger_container_number",
            }
            product_rows = _list(d.get("product_view_rows"))
            projects = _list(d.get("projection"))
            if (chosen is None or "products" in chosen) and (product_rows or (
                    chosen is None and PRODUCT_DETAIL_FIELDS.intersection(projects))):
                rows = product_rows or _list(d.get("records"))
                projected = [{canonical.get(k, k): v for k, v in row.items()
                              if isinstance(k, str) and (k in projects or k == "source_ref" or
                                  (product_rows and not observation.arguments.get("fields")))}
                             for row in rows if isinstance(row, dict)]
                offset = _count(d.get("offset")) or 0
                view = replace(turn, item_offset=offset,
                               item_limit=len(projected) if chosen is not None else turn.item_limit)
                items = {"items": projected, "item_offset": offset, "matched_item_rows": d.get("matched_rows"),
                         "data_status": "ok"}
                if table := _product_block(view, observation, items, source, sparse_columns=True):
                    add(table, ("table", name, repr(observation.arguments)))
            if chosen and "records" in chosen and (table := _record_block(name, d, source)):
                add(table, ("records", name, repr(observation.arguments)))
        if (chosen and "conflicts" in chosen and name == "reconcile_records" and d.get("data_status") == "ok"
                and (conflicts := _conflicts_block(name, d, _canonical_source(d)))):
            add(conflicts, ("conflicts", repr(observation.arguments)))
        if name == SUMMARY_TOOL and raw_source in _LEDGER_SOURCE_NAMES:
            add(_summary_block(d, ledger, turn.summary_fields), ("summary",))
        if name in _LEDGER_LOOKUPS | _JOIN and (raw_source in _LEDGER_SOURCE_NAMES or
                                                  raw_source == ledger_name + " + Safecube Sandbox"):
            if not turn.cabinet_only and (table := _product_block(turn, observation, d, ledger)):
                add(table, ("table", name, tuple(observation.arguments.values()), table.offset))
            for raw in _list(d.get("containers"))[:6]:
                number = _text(raw)
                if number:
                    add(ContainerBlock(tool=name, provenance=ledger, data_status=d["data_status"],
                                       requested_number=number, container_number=number),
                        ("container", "ledger", number))
        if d.get("simulated") is not True:
            continue
        if name in (ETA_HISTORY_TOOL, SCHEDULE_TOOL) and "eta" not in hidden:
            block = _history_block(name, d)
            add(block, ("history", name, block.requested_number, block.sandbox_query_number))
        if name in ("track_container", "get_eta", VESSEL_TOOL):
            identity = _shipment_keys(d, requested=observation.arguments.get("container_number"))
            number = identity["sandbox_query_number"]
            for block in _transport_blocks(observation, d, _data(shipments.get(number)), identity,
                                           hidden):
                add(block, (block.type, "sandbox", identity["requested_number"], number))
        if name in _JOIN:
            for raw in _list(d.get("shipments"))[:6]:
                row = _data(raw)
                tracking = _data(row.get("tracking"))
                if not row or (name == TRACK_INVENTORY_TOOL and not row.get("sandbox_query_number")):
                    continue
                identity = _shipment_keys(tracking, requested=row.get("ledger_container_number"),
                                          sandbox_number=row.get("sandbox_query_number"))
                number = identity["sandbox_query_number"]
                for block in _transport_blocks(observation, tracking or {"data_status": row.get("data_status")},
                                               _data(shipments.get(number)), identity, hidden):
                    add(block, (block.type, "sandbox", identity["requested_number"], number))
    return blocks
