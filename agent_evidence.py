"""Turn-local, typed observations for native tool calls and grounded rendering.

The model may write normal prose and optionally cite references. Only the
backend supplies the values rendered into references or visual components.
Tool results stay on the backend; only bounded, explicitly projected facts go to
the model. No arbitrary JSON-path dereferencing or spreadsheet-provided code.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from math import isfinite
import re

from data_query import QUERY_FIELDS


_MAX_RESULTS = 24
_MAX_FACTS = 88
_MAX_VALUE = 220
_FIELDS = frozenset(QUERY_FIELDS) | {
    "ledger_container_number", "quantity_unit", "relationship_status", "contract_or_invoice",
    "imo", "mmsi", "scac", "sandbox_query_number", "vessel_role", "availability",
}
_TRANSPORT = frozenset({
    "track_container", "get_eta", "track_associated_vessel", "track_workspace_containers",
    "track_store_shipments", "track_contract_shipments",
})
_HISTORY = frozenset({"get_eta_history", "check_schedule_changes"})
_LOCAL_COUNTS = {
    "matched_rows", "matched_item_rows", "unique_containers", "unique_container_count", "known_container_count",
    "unique_skus", "sku_count", "store_count", "contract_count", "group_count", "value_count",
    "observation_count", "event_count", "issues_total", "store_count_lower_bound", "store_count_upper_bound",
    "unassigned_group_rows", "ambiguous_store_rows", "ambiguous_quantity_rows", "disputed_container_count",
    "conflicting_quantity_rows", "missing_container_rows", "unknown_unit_rows", "unmatched_rows",
    "deduplicated_rows", "excluded_rollup_rows", "missing_quantity_rows", "missing_unit_rows",
    "vessel_count", "conflicting_container_count", "items_unassigned_count", "tracker_record_count",
}
_STATUS_TEXT = {
    "no_sources": ("当前工作区尚未导入内部数据源", "No internal sources are currently loaded in this workspace"),
    "source_unavailable": ("选中的数据源暂时无法读取", "The selected sources are currently unreadable"),
    "source_not_found": ("当前工作区未找到选中的数据源", "The selected source was not found in this workspace"),
    "no_matches": ("在本次查询范围内没有匹配记录", "No records match this query"),
    "no_data": ("本次查询没有可用数据", "No data was available for this query"),
    "field_missing": ("查询范围内未映射所需字段", "The requested field is not mapped in this scope"),
    "field_empty": ("查询范围内所需字段已映射，但没有可用值", "The requested field is mapped but has no available values in this scope"),
    "ambiguous_relationship": ("现有证据不足以确认对应关系", "The available evidence does not confirm the relationship"),
    "link_conflict": ("数据源报告的关联值有冲突", "The sources report conflicting values"),
    "ambiguous_voyage": ("记录可能对应不同航程，尚未确认具体航程", "The records may refer to different voyages; the exact voyage is unconfirmed"),
    "no_history": ("没有可用的 ETA 历史观察", "No ETA history is available"),
    "no_tracking": ("本次没有取得可用的运输追踪结果", "No transport tracking data was available for this query"),
    "unmapped": ("该柜号没有可用的 Sandbox 查询编号", "This container has no available Sandbox query number"),
    "sandbox_not_configured": ("当前未配置 Sandbox 查询", "Sandbox tracking is not configured"),
    "timeout": ("查询超时", "The query timed out"),
    "error": ("本次工具查询失败", "This tool request failed"),
    "invalid_arguments": ("工具未接受本次查询参数", "The tool did not accept these query parameters"),
    "partial": ("本次只有部分数据可用", "Only part of the requested data is available"),
    "current_fetch_failed": ("未取得新的 ETA，已有历史记录仍可查看", "A new ETA was not retrieved; existing history is still available"),
    "current_not_recorded": ("最新查询没有写入历史", "The latest lookup was not recorded in history"),
    "current_not_latest": ("当前查询未能确认最新的 ETA 观察", "This query did not establish the latest ETA observation"),
    "access_denied": ("本次查询缺少访问权限", "Access was denied for this query"),
    "external_declined": ("按你的要求，本轮未查询外部运输接口", "No external transport service was queried, as requested"),
    "budget_exhausted": ("本轮达到工具调用预算", "The tool budget for this turn was reached"),
}
_STATUS_ALIAS = {
    "no_source": "no_sources", "no_data_sources": "no_sources", "not_connected": "no_sources",
    "no_match": "no_matches", "not_found": "no_matches", "no_results": "no_matches",
    "failed": "error", "tool_error": "error", "tool_exception": "error",
    "no_containers": "no_data", "no_items": "no_data", "not_available": "no_data",
    "invalid_tool_call": "invalid_arguments", "unsupported_tool": "invalid_arguments",
    "unknown_tool": "invalid_arguments", "internal_error": "error", "api_error": "error",
    "tool_timeout": "timeout", "budget_exceeded": "budget_exhausted",
    "unverified_container": "ambiguous_relationship", "ambiguous_container": "ambiguous_relationship",
    "ambiguous_store": "ambiguous_relationship", "source_required": "no_sources",
    "items_source_unavailable": "field_missing",
}
_REF = re.compile(r"\[\[(f[1-9][0-9]{0,3})\]\]")
_CREDENTIAL = re.compile(
    r"(?i)(?:\b(?:sk[-_]|cli_|xox[bpars]-|gh[pousr]_|eyJ)[A-Za-z0-9_.-]{14,}"
    r"|\bBearer\s+[A-Za-z0-9._-]{8,}|(?:api[_ -]?key|token|secret)\s*[:=]\s*[^\s,;]+)"
)
_URL = re.compile(r"(?i)\b(?:https?://|mailto:|file:)")
class EvidenceError(ValueError):
    """A bounded, machine-readable error suitable for one synthesis correction."""

    def __init__(self, kind: str):
        self.kind = kind
        super().__init__(kind)


@dataclass(frozen=True)
class ViewSelection:
    evidence_id: str
    block_types: tuple[str, ...]


@dataclass(frozen=True)
class _Fact:
    ref: str
    result_id: str
    kind: str
    label: str
    value: str | int | float | bool
    state: str | None = None

    def public(self):
        return {"ref": self.ref, "kind": self.kind, "label": self.label, "value": self.value}


def _mapping(value):
    return value if isinstance(value, Mapping) else {}


def _sequence(value):
    return value if isinstance(value, (tuple, list)) else ()


def _literal(value):
    if type(value) is bool or type(value) is int and -10**18 <= value <= 10**18:
        return value
    if type(value) is float and isfinite(value):
        return value
    if isinstance(value, Decimal) and value.is_finite():
        value = str(value)
    if not isinstance(value, str):
        return None
    value = " ".join(value.split())
    if not value or _CREDENTIAL.search(value) or _URL.search(value):
        return None
    # Drop embedded control marks rather than carrying them into UI/frameworks.
    value = re.sub(r"[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069<>`]", "", value)
    return value[:_MAX_VALUE] or None


def _code(value):
    return value if isinstance(value, str) and re.fullmatch("[a-zA-Z][a-zA-Z0-9_.-]{0,60}", value) else None


def _source_identifier(value):
    return value if isinstance(value, str) and re.fullmatch("[a-zA-Z0-9_-]{1,120}", value) else None


def _column(value):
    return value if isinstance(value, str) and (value in _FIELDS or re.fullmatch("custom_[0-9]{1,3}", value)) else None


def _display(value):
    if type(value) is bool:
        return "true" if value else "false"
    return str(value).replace("[[", "［［").replace("]]", "］］")


def _utf_display_source(value):
    return _literal(value.replace("\\", "/").rsplit("/", 1)[-1]) if isinstance(value, str) else None


def _language(value):
    return "zh" if str(value).lower().startswith(("zh", "chinese")) else "en"


class EvidenceCatalog:
    """Private to one turn / one immutable workspace snapshot."""

    def __init__(self):
        self._facts = {}
        self._results = {}

    def manifest(self):
        return list(self._results.values())

    def add(self, tool, args, result, metadata=None):
        """Register one trusted execution; returns a compact tool message."""
        if len(self._results) >= _MAX_RESULTS:
            raise EvidenceError("evidence_budget_exhausted")
        data, args, side = _mapping(result), _mapping(args), _mapping(metadata)
        result_id = f"r{len(self._results) + 1}"
        status = _code(data.get("data_status")) or "error"
        result_fields = {}
        for code_key in ("reason", "scope", "metric", "field", "workspace_status", "no_data_reason"):
            value = _code(data.get(code_key))
            if value:
                result_fields[code_key] = value
        for number_key in ("offset", "next_offset", "item_next_offset", "matched_rows", "value_count"):
            value = data.get(number_key)
            if type(value) is int and 0 <= value <= 10**12:
                result_fields[number_key] = value
        for flag in ("partial", "truncated", "items_truncated", "groups_truncated", "shipments_truncated"):
            if type(data.get(flag)) is bool:
                result_fields[flag] = data[flag]
        fields = [column for k in _sequence(data.get("projection"))[:20] if (column := _column(k))]
        if tool in {"query_records", "aggregate_records"}:
            result_fields["grain"] = "container" if data.get("grain") == "container" else "source_row"
        if fields:
            result_fields["fields"] = fields
        field_status = {field: state for k, v in _mapping(data.get("field_status")).items()
                        if (field := _column(k)) and (state := _code(v))}
        if field_status:
            result_fields["field_status"] = dict(list(field_status.items())[:24])
        source_ids = [sid for raw in _sequence(data.get("source_ids"))[:24] if (sid := _source_identifier(raw))]
        if source_ids:
            result_fields["source_ids"] = source_ids
        selectors = []
        for query in _sequence(args.get("filters"))[:8]:
            criterion = _mapping(query)
            field, operation = _column(criterion.get("field")), _code(criterion.get("op"))
            if not field or not operation:
                continue
            target = criterion.get("value")
            value = ([part for raw in target[:10] if (part := _literal(raw)) is not None]
                     if isinstance(target, list) else _literal(target))
            selectors.append({"field": field, "op": operation, **({"value": value} if value is not None else {})})
        if selectors:
            result_fields["filters"] = selectors

        origins = (data.get("business_source"), data.get("source"), data.get("ledger_source"))
        sandbox = data.get("simulated") is True or "Sandbox demo dataset" in origins
        facts, seen, facts_truncated = [], set(), False

        def emit(label, val, kind="value", state=None):
            nonlocal facts_truncated
            if (label := _literal(label)) is None:
                return
            val = _literal(val)
            key = (label, val, kind)
            if val is None or key in seen:
                return
            if len(facts) >= _MAX_FACTS:
                facts_truncated = True
                return
            seen.add(key)
            ref = f"f{len(self._facts) + 1}"
            fact = _Fact(ref, result_id, kind, label, val, state)
            self._facts[ref] = fact
            public = fact.public()
            if kind == "source_name":
                public["value"] = "[available via reference]"
            facts.append(public)

        def state(label, val):
            if (code := _code(val)) is not None:
                code = _STATUS_ALIAS.get(code, code)
                if code in _STATUS_TEXT:
                    emit(label, code, "status", code)

        def pick(row, prefix, keys):
            for field in keys:
                val = row.get(field)
                if field == "relationship_status":
                    state(f"{prefix}{field}", val)
                elif field in {"transport_status", "event_at", "event_code", "eta", "eta_latest",
                               "eta_original", "atd", "ata", "etd", "voyage_number"}:
                    emit(f"{prefix}{field}", val, "transport")
                else:
                    emit(f"{prefix}{field}", val)

        if status != "ok":
            state("data_status", status if status in _STATUS_TEXT or status in _STATUS_ALIAS else "error")
        discoveries = []
        for i, item in enumerate(_sequence(data.get("text_discovery"))[:8], 1):
            item = _mapping(item)
            field = _column(item.get("field"))
            if not field:
                continue
            subset = {"field": field, "candidate_count": item.get("candidate_count"),
                      "ambiguous": item.get("ambiguous") is True, "truncated": item.get("truncated") is True}
            candidates = []
            for n, raw in enumerate(_sequence(item.get("candidates"))[:12], 1):
                prefix = f"discovery[{i}].candidate[{n}]"
                if isinstance(raw, Mapping):
                    row = {k: v for k in ("store_id", "store_name") if (v := _literal(raw.get(k))) is not None}
                    pick(row, f"{prefix}.", tuple(row))
                    candidates.append(row)
                elif (value := _literal(raw)) is not None:
                    emit(prefix, value)
                    candidates.append(value)
            subset["candidates"] = candidates
            discoveries.append(subset)
        if discoveries:
            result_fields["text_discovery"] = discoveries
        if data.get("partial") is True:
            state("coverage_status", "partial")
        for field, result_state in field_status.items():
            state(f"field_status.{field}", result_state)

        for key in (k for k in data if k in _LOCAL_COUNTS):
            if (status in ("ok", "partial", "no_matches", "ambiguous_relationship")
                    or key in ("observation_count", "unique_containers", "unique_container_count")):
                emit(key, data[key], "number")
        supports = set()
        if tool == "inspect_data_sources":
            rows = _sequence(data.get("sources"))
            emit("source_count", len(rows), "number")
            emit("available_source_count", sum(_mapping(s).get("status") == "available" for s in rows), "number")
            structured_sources = []
            for index, raw in enumerate(rows[:16], 1):
                row = _mapping(raw)
                prefix = f"source[{index}]."
                # Actual filenames/sheet names may be displayed via slots, but
                # not copied into the business context sent to the model.
                source_id = _source_identifier(row.get("source_id"))
                emit(f"{prefix}name", _utf_display_source(row.get("name")), "source_name")
                emit(f"{prefix}sheet_name", row.get("sheet_name"), "source_name")
                pick(row, prefix, ("source_id", "purpose", "kind", "status", "record_count"))
                structured_sources.append({
                    k: value for k in ("source_id", "purpose", "kind", "status")
                    if (value := _code(row.get(k))) is not None
                } | {k: [v for field in _sequence(row.get(k))[:40] if (v := _column(field))]
                     for k in ("mapped_fields", "available_fields", "empty_fields")})
                if source_id is not None:
                    structured_sources[-1]["source_id"] = source_id
            result_fields["sources"] = structured_sources
        elif tool == "aggregate_records":
            field = result_fields.get("field", "rows")
            metric = result_fields.get("metric", "count")
            emit(f"{metric}.{field}", data.get("value"), "number")
            self._aggregates(data, f"{field}.", emit, pick)
            for i, item in enumerate(_sequence(data.get("groups"))[:14], 1):
                group = _mapping(item)
                prefix = f"group[{i}]."
                for key, value in _mapping(group.get("group")).items():
                    if not _column(key):
                        continue
                    if isinstance(value, Mapping):
                        pick(value, f"{prefix}{key}.", ("store_name", "store_id"))
                    else:
                        emit(f"{prefix}{key}", value)
                emit(f"{prefix}{metric}.{field}", group.get("value"), "number")
                self._aggregates(group, f"{prefix}{field}.", emit, pick, limit=2)
        elif tool == "reconcile_records":
            issues = _sequence(data.get("issues"))
            for key, val in list(_mapping(data.get("counts")).items())[:12]:
                if _code(key) and type(val) is int:
                    emit(f"reconciliation.{key}", val, "number")
            for i, row in enumerate(issues[:12], 1):
                row = _mapping(row)
                prefix = f"issue[{i}]."
                pick(row, prefix, ("field", "status", "ledger_value", "tracker_value", "contract_number",
                                   "invoice_number", "loading_number", "container_number"))
                for role in ("ledger", "tracker"):
                    origin = _mapping(row.get(role))
                    emit(f"{prefix}{role}.file", _utf_display_source(origin.get("file")), "source_name")
                    emit(f"{prefix}{role}.sheet", _literal(origin.get("sheet")), "source_name")
                    emit(f"{prefix}{role}.row", origin.get("row"), "number")
            if issues:
                supports.add("conflicts")
        else:
            rows = _sequence(data.get("records")) if tool == "query_records" else _sequence(data.get("items"))
            projections = fields or tuple(k for k in ("sku", "product_name", "quantity", "unit", "quantity_unit",
                "store", "store_name", "store_id", "contract_number", "invoice_number", "container_number",
                "ledger_container_number", "vessel_name", "voyage_number", "eta"))
            if rows and status in ("ok", "partial"):
                view_rows = _sequence(data.get("product_view_rows")) if data.get("has_product_view") is True else ()
                additional = tuple(k for k in ("sku", "product_name", "quantity", "unit", "store_name",
                                                "contract_number", "invoice_number", "container_number") if k not in projections)
                for i, row in enumerate(rows[:14], 1):
                    pick(_mapping(row), f"row[{i}].", projections)
                    for j, v in enumerate(_sequence(row.get("ambiguous_voyages"))[:4], 1):
                        emit(f"row[{i}].ambiguous_voyage[{j}]", v)
                    for field, values in _mapping(row.get("conflicts")).items():
                        if field in projections:
                            for j, v in enumerate(_sequence(values)[:4], 1):
                                emit(f"row[{i}].conflict.{field}[{j}]", v)
                # Display columns come from the same deterministic page. Add
                # only these fields, never raw columns or cell references.
                for i, row in enumerate(view_rows[:14], 1):
                    pick(_mapping(row), f"row[{i}].", additional)
                if tool == "query_records":
                    supports.add("records")
                if ((tool == "query_records" and data.get("has_product_view") is True)
                        or (tool != "query_records" and {"sku", "product_name", "quantity"} & set(projections))):
                    supports.add("products")
            for i, row in enumerate(_sequence(data.get("containers"))[:24], 1):
                if isinstance(row, Mapping):
                    pick(row, f"container[{i}].", ("container_number", "ledger_container_number", "vessel_name"))
                else:
                    emit(f"container[{i}].container_number", row)
            if _sequence(data.get("containers")) and status in ("ok", "partial"):
                supports.add("container")
            if tool == "get_ledger_summary" and status == "ok":
                supports.add("ledger_summary")
                pick(data, "", ("distinct_sku_count", "distinct_container_count", "item_row_count"))
                for i, name in enumerate(_sequence(data.get("stores"))[:16], 1):
                    emit(f"store[{i}].name", name)
            if tool in _TRANSPORT:
                self._transport(data, side, emit, pick, state, supports)
            if tool in _HISTORY:
                self._history(data, emit, pick, supports)
        if facts_truncated:
            result_fields["facts_truncated"] = True
        if tool in _TRANSPORT and status == "ok":
            # Make decisive normalized transport outcomes easy to find. Keep a
            # carrier ETA separate from all uploaded/planned field atoms.
            eta = _mapping(data.get("eta"))
            value = _literal(eta.get("time"))
            if value is not None:
                result_fields["carrier_eta"] = {"time_with_zone": value, **{
                    key: v for key in ("source", "time_kind", "location")
                    if (v := _literal(eta.get(key))) is not None}}
        if tool == "aggregate_records" and _literal(data.get("value")) is not None:
            result_fields["computed_value"] = _literal(data["value"])
        if sandbox:
            result_fields["simulated"] = True
        if origin := _literal(data.get("business_source") or data.get("source")):
            result_fields["source"] = origin
        current = {"result_id": result_id, "tool": str(tool)[:100], "data_status": status, **result_fields,
                   "facts": facts, "supports_views": sorted(supports)}
        self._results[result_id] = current
        return current

    @staticmethod
    def _aggregates(data, prefix, emit, pick, *, limit=32):
        for unit, quantity in list(_mapping(data.get("quantity_by_unit")).items())[:12]:
            unit = _literal(unit)
            if unit and (amount := _literal(quantity)) is not None:
                emit(f"{prefix}quantity_by_unit.{unit}", f"{amount} {unit}", "quantity")
        for i, value in enumerate(_sequence(data.get("values"))[:limit], 1):
            label = f"{prefix}value[{i}]"
            if isinstance(value, Mapping):
                pick(value, f"{label}.", ("store_name", "store_id", "matched_rows"))
            else:
                emit(label, value)

    @staticmethod
    def _transport(data, side, emit, pick, state, supports):
        upstream = _mapping(side.get("shipments"))
        shipments = _sequence(data.get("shipments"))
        if not shipments:
            shipments = (data,)
        for index, raw in enumerate(shipments[:6], 1):
            shipment = _mapping(raw)
            tracking = _mapping(shipment.get("tracking")) if len(shipments) != 1 or "tracking" in shipment else shipment
            prefix = f"shipment[{index}]."
            pick(shipment, prefix, ("requested_number", "ledger_container_number", "sandbox_query_number"))
            shipment_status = shipment.get("data_status")
            state(f"{prefix}data_status", shipment_status)
            if shipment_status != "ok" or tracking.get("data_status") not in ("ok", None):
                continue
            query_number = shipment.get("sandbox_query_number")
            detail = _mapping(upstream.get(query_number)) if isinstance(query_number, str) else {}
            supports.add("container")
            pick(tracking, prefix, ("transport_status", "carrier_updated_at", "vessel_role", "ais_status",
                                   "ais_data_status", "fetched_at", "event_count"))
            if tracking.get("ais_data_status") == "position_missing":
                state(f"{prefix}ais_position_status", "field_empty")
            eta = _mapping(tracking.get("eta"))
            if not eta and "eta" in tracking:
                state(f"{prefix}eta_status", "field_empty")
            pick(eta, f"{prefix}eta.", ("value", "at", "eta", "date", "location", "time", "time_kind",
                                          "source", "is_actual", "data_updated_at", "pod"))
            for key in ("vessel", "ais_vessel", "carrier", "pol", "pod"):
                row = _mapping(tracking.get(key)) or _mapping(detail.get(key))
                pick(row, f"{prefix}{key}.", ("name", "imo", "mmsi", "voyage_number", "scac", "unlocode"))
            for key in ("ais_position", "container_position"):
                row = _mapping(tracking.get(key)) or _mapping(detail.get(key))
                pick(row, f"{prefix}{key}.", ("lat", "lng", "lon", "latitude", "longitude", "updated_at",
                                              "position_at", "recorded_at", "data_updated_at"))
                latitude = row.get("latitude", row.get("lat"))
                longitude = row.get("longitude", row.get("lng", row.get("lon")))
                if type(latitude) in (int, float) and type(longitude) in (int, float) and (
                        -90 <= latitude <= 90 and -180 <= longitude <= 180):
                    supports.add("ais")
            if _sequence(detail.get("route_segments")):
                supports.add("ais")
            events = _sequence(tracking.get("events"))
            if events:
                supports.add("timeline")
            if (transport_status := _code(tracking.get("data_status"))) not in ("ok", None):
                state(f"{prefix}tracking_status", transport_status)
            for i, event in enumerate(events[:6], 1):
                event = _mapping(event)
                key = f"{prefix}event[{i}]."
                pick(event, key, ("event_code", "description", "event_at", "time_kind", "voyage_number"))
                pick(_mapping(event.get("location")), f"{key}location.", ("name", "unlocode"))
        for i, row in enumerate(_sequence(data.get("saved_transport"))[:6], 1):
            prefix = f"saved_transport[{i}]."
            pick(_mapping(row), prefix, ("container_number", "vessel_name", "voyage_number",
                                         "transport_status", "eta", "eta_latest", "eta_original"))

    @staticmethod
    def _history(data, emit, pick, supports):
        pick(data, "", ("requested_number", "sandbox_query_number"))
        if _sequence(data.get("history")) or any(_mapping(data.get(k)) for k in ("latest", "previous")):
            supports.add("eta_history")
        for name in ("latest", "previous", "recorded_observation"):
            row = _mapping(data.get(name))
            pick(row, f"{name}.", ("eta", "queried_at", "data_updated_at", "transport_status",
                                    "pod_name", "pod_unlocode", "data_status"))
            pick(_mapping(row.get("eta")), f"{name}.eta.", ("value", "at", "eta", "date", "time", "time_kind"))
        diff = _mapping(data.get("comparison"))
        pick(diff, "comparison.", ("status", "reason", "delta_seconds", "delta_microseconds"))
        seconds = diff.get("delta_seconds")
        if type(seconds) is int and abs(seconds) < 10**12:
            emit("comparison.delta_hours", str(Decimal(seconds) / Decimal(3600))[:40], "number")

    def hydrate_text(self, text, *, language):
        """Optional references hydrate typed values without imposing a prose grammar."""
        language = _language(language)
        missing = False

        def render(match):
            nonlocal missing
            fact = self._facts.get(match.group(1))
            if fact is None:
                missing = True
                return ""
            if fact.state:
                return _STATUS_TEXT[fact.state][language == "en"]
            value = _display(fact.value)
            before = text[max(text.rfind("\n", 0, match.start()) + 1, match.start() - 48):match.start()].rstrip(" *`(")
            repeated = re.search(r"(?<![A-Za-z0-9])" + re.escape(value) + r"$", before, re.I)
            return "" if repeated else value

        return _REF.sub(render, text), missing
