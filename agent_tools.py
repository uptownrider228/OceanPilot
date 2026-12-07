"""将已验证的业务函数包装为有限、只读且可校验的 LLM 工具。"""

from dataclasses import dataclass
from datetime import datetime, timezone
import json
from threading import Event, Lock

from feishu_client import FeishuError
from internal_logistics import (
    LedgerUnavailable, get_ledger_summary, get_unique_containers, lookup_key, query_by_container, query_by_contract, query_by_sku, query_by_store,
)
from logistics_tools import get_associated_vessel, get_eta, get_transport_events, get_vessel_info, normalize_response
from safecube_client import SANDBOX_NUMBERS, SafecubeClient, SafecubeError
from schedule_monitor import EtaHistory, ScheduleHistoryError
from shipment_integration import (
    SandboxMappingError, load_sandbox_mapping, track_contract_shipments, track_store_shipments,
)


ITEM_LIMIT = 18
BOX_LIMIT = 6
STORE_SUMMARY_LIMIT = 100
SUMMARY_TOOL = "get_ledger_summary"
SOURCE_STATUS_TOOL = "get_workspace_sources"
INVENTORY_TOOL = "get_container_inventory"
TRACK_INVENTORY_TOOL = "track_workspace_containers"
INVENTORY_ITEMS_TOOL = "get_container_items"
VESSEL_TOOL = "track_associated_vessel"
SCHEDULE_TOOL = "check_schedule_changes"
ETA_HISTORY_TOOL = "get_eta_history"
_HTTP_ROUTE_SEGMENTS_LIMIT = 32
_HTTP_ROUTE_POINTS_LIMIT = 1024


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    arg: str | None = None
    arg_description: str = ""

    def schema(self):
        properties = {} if self.arg is None else {
            self.arg: {"type": "string", "minLength": 1, "maxLength": 120, "description": self.arg_description}
        }
        return {"type": "function", "function": {
            "name": self.name, "description": self.description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": list(properties),
                "additionalProperties": False,
            },
        }}


TOOLS = (
    ToolSpec(SUMMARY_TOOL, "汇总当前已连接内部台账：门店列表与数量、去重合同/柜号/SKU 数量和商品行数。"
             "适用于问全表一共有几个、有哪些或汇总；不接收门店、合同、SKU 或柜号，不访问外部运输接口。"
             "Summarize the entire ledger and count/list distinct entities."),
    ToolSpec("track_container", "查询单柜的沙盒运输状态、船舶和时间线（长列表为预览）。Track one container.",
             "container_number", "台账柜号或官方沙盒测试编号。"),
    ToolSpec("query_by_store", "查询精确门店名对应的当前台账柜号和商品（如有明细）。只查内部台账，不调用外部接口。",
             "store", "复制用户完整输入或已核实引用中的门店原名，包括“门店”“分店”等后缀，不缩写。"),
    ToolSpec("query_by_contract", "查询合同下已记录的 SKU、数量和柜号（如有明细）。不查外部运输状态。",
             "contract", "内部台账合同号的完整文本；不要把独立发票号当作合同号。"),
    ToolSpec("query_by_sku", "查询该 SKU 关联的货物、订单和柜号；保留前导零。",
             "sku", "完整 SKU 文本，不是整数。"),
    ToolSpec("query_by_container", "按精确柜号查询当前台账的已存记录；若有商品级明细，也列出已核实的 SKU 和合同。注意：结果中的船名、航次、ETA 等已存字段不是外部实时更新。",
             "container_number", "完整台账柜号。"),
    ToolSpec("track_store_shipments", "按门店查询可核实的柜号及 Safecube 沙盒运输状态、ETA 和船舶。缺失或冲突的柜号不用于追踪。",
             "store", "内部台账目的门店的原名；存在歧义时先询问。"),
    ToolSpec("track_contract_shipments", "按合同查询可核实的柜号及沙盒运输状态、ETA 和船舶。只确认已知柜号，不推断商品装柜关系。",
             "contract", "内部台账合同号的完整文本；不要把独立发票号当作合同号。"),
    ToolSpec("get_eta", "只查询一个柜的预计到港时间和卸货港；输出是沙盒模拟数据。",
             "container_number", "台账柜号或官方沙盒测试编号。"),
    ToolSpec(VESSEL_TOOL, "根据柜号查询关联船舶的 AIS 位置和更新时间，并区分集装箱位置。"
             "Use for AIS/location of a shipment's associated vessel; Sandbox only.",
             "container_number", "台账柜号或官方沙盒测试编号；不接受独立的船名、IMO 或 MMSI。"),
    ToolSpec(SCHEDULE_TOOL, "刷新一个柜的沙盒 ETA，与同航程、同目的港、同一 ETA 定义的历史观察比较。"
             "Use for ETA changes, delays or early arrival; Sandbox only.",
             "container_number", "台账柜号或官方沙盒测试编号。"),
    ToolSpec(ETA_HISTORY_TOOL, "只读一个柜的本地 ETA 历史，不刷新接口。"
             "Use for earlier saved ETA observations; Sandbox only.",
             "container_number", "台账柜号或官方沙盒测试编号。"),
)
# These read-only tools exist only in a browser-scoped workspace, not in the legacy CLI.
WORKSPACE_SPECS = (
    ToolSpec(SOURCE_STATUS_TOOL, "核实当前工作区实际可用的数据源、字段和导入状态；无需任何用户参数，不调用运输接口。"
             "List active data sources and available fields. Do not infer connection status from a user message."),
    ToolSpec(INVENTORY_TOOL, "统计、列出当前工作区的去重柜号、台账船舶及已存 ETA／状态。只读本地，不查询实时运输。"
             "Use for workspace-wide container counts, container lists and reported vessels; no By SKU dependency."),
    ToolSpec(TRACK_INVENTORY_TOOL, "查看当前工作区集装箱的最新可用位置、状态、ETA 和节点。仅查询可核实的供应商官方 Sandbox 测试号；"
             "普通柜号只提供台账记录，冲突柜号不发请求。Use only for the entire imported container inventory, not a single box or filtered group."),
    ToolSpec(INVENTORY_ITEMS_TOOL, "列出已核实关联到当前工作区集装箱的商品。排除未分配及冲突行，不需要指定其中一个柜号。"
             "Use only for the entire workspace inventory, not an explicit list, store or contract. No external call."),
)
WORKSPACE_TOOL_NAMES = frozenset(spec.name for spec in WORKSPACE_SPECS)
SPECS = {tool.name: tool for tool in (*TOOLS, *WORKSPACE_SPECS)}
if len(SPECS) != len(TOOLS) + len(WORKSPACE_SPECS):
    raise ValueError("duplicate logistics tool name")

_LEDGER_QUERIES = {
    "query_by_store": query_by_store, "query_by_contract": query_by_contract, "query_by_sku": query_by_sku,
    "query_by_container": query_by_container,
}
_SHIPMENT_QUERIES = {
    "track_store_shipments": track_store_shipments, "track_contract_shipments": track_contract_shipments,
}
LEDGER_TOOLS = frozenset({SUMMARY_TOOL, *_LEDGER_QUERIES})
TRANSPORT_TOOLS = frozenset({"track_container", "get_eta", VESSEL_TOOL, SCHEDULE_TOOL, ETA_HISTORY_TOOL,
                             TRACK_INVENTORY_TOOL, *_SHIPMENT_QUERIES})


def tool_schemas(*, include_transport=True, allowed_names=None):
    allowed = None if allowed_names is None else frozenset(allowed_names)
    registered = TOOLS if allowed is None else (*TOOLS, *WORKSPACE_SPECS)
    return [tool.schema() for tool in registered
            if (allowed is None or tool.name in allowed) and
            (include_transport or tool.name not in TRANSPORT_TOOLS)]


def _unique_pairs(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate keys")
    return result


def validate_tool_call(name, arguments):
    """白名单工具只接受规定的 JSON 参数；全局汇总无须任何实体。"""
    if name not in SPECS:
        return None, "unknown_tool"
    if not isinstance(arguments, str) or len(arguments) > 4096:
        return None, "invalid_arguments"
    try:
        values = json.loads(arguments, object_pairs_hook=_unique_pairs)
    except (ValueError, RecursionError):
        return None, "invalid_arguments"
    key = SPECS[name].arg
    if key is None:
        return (None, None) if isinstance(values, dict) and not values else (None, "invalid_arguments")
    if not isinstance(values, dict) or set(values) != {key} or not isinstance(values[key], str):
        return None, "invalid_arguments"
    value = values[key].strip()
    if not value or len(value) > 120 or not value.isprintable():
        return None, "invalid_arguments"
    return value, None


def _clip(value, limit=180):
    return value[:limit] if isinstance(value, str) else value


def _pick(value, keys):
    return {key: _clip(value.get(key)) for key in keys} if value else None


def _safe_business_code(value):
    if isinstance(value, str) and len(value) <= 80 and all(c.isascii() and (c.isalnum() or c in "_-.") for c in value):
        return value
    return None


def _item_summary(items, *, offset, limit):
    keys = ("contract_number", "sku", "product_name", "quantity", "quantity_unit", "store", "ledger_container_number")
    boxes = get_unique_containers(items)
    page_items = items[offset:offset + limit]
    page_end = offset + len(page_items)
    return {"matched_item_rows": len(items), "containers": [_clip(box, 120) for box in boxes[:BOX_LIMIT]],
            "unique_containers": len(boxes),
            "items": [_pick(x, keys) for x in page_items], "items_truncated": len(page_items) < len(items),
            "item_offset": offset, "item_limit": limit,
            "item_next_offset": page_end if page_end < len(items) else None}


def _tracking(snapshot, event_limit=0):
    data = {"source": "Safecube Sandbox", "simulated": True, "data_status": snapshot["data_status"],
            "no_data_reason": _safe_business_code(snapshot.get("no_data_reason")),
            "api_container_number": _clip(snapshot.get("container_number")),
            "transport_status": _clip(snapshot.get("transport_status")), "eta": get_eta(snapshot),
            "carrier": _pick(snapshot.get("carrier"), ("name", "scac"))}
    for role in ("pol", "pod"):
        data[role] = _pick((snapshot["route"][role] or {}).get("location"), ("name", "unlocode"))
    if event_limit:
        info = get_vessel_info(snapshot)
        data.update(vessel=_pick(info.get("vessel"), ("name", "imo", "voyage_number")),
                    vessel_role=info.get("vessel_role"), ais_status=info.get("ais_status"),
                    ais_position=info.get("position"), carrier_updated_at=snapshot["source"].get("carrier_updated_at"),
                    warnings=snapshot.get("parser_warnings", []))
        events = get_transport_events(snapshot)
        data["event_count"], data["events_truncated"] = len(events), len(events) > event_limit
        data["events"] = [{
            **_pick(e, ("event_code", "description", "event_at", "time_kind", "voyage_number")),
            "location": _pick(e.get("location"), ("name", "unlocode")),
            "vessel": _pick(e.get("vessel"), ("name", "imo")),
        } for e in events[:event_limit]]
    return data


@dataclass(frozen=True)
class ToolIO:
    feishu_reads: int = 0
    safecube_requests: int = 0


class _PerTurnSafecube:
    """重用同一轮的成功/错误响应；软超时后不开始新的外部请求。"""

    def __init__(self, upstream, cancelled, on_request, on_result):
        self._upstream, self._cancelled = upstream, cancelled
        self._on_request, self._on_result = on_request, on_result
        self._cache = {}

    def get_shipment(self, number):
        if self._cancelled.is_set():
            raise SafecubeError("timeout", "本轮工具已停止。")
        if number not in self._cache:
            if len(self._cache) >= BOX_LIMIT:
                raise SafecubeError("request_limit", "本轮沙盒查询量达到上限。")
            started = False
            try:
                if self._upstream is None:
                    with SafecubeClient.from_env() as client:
                        self._on_request()
                        started = True
                        self._cache[number] = client.get_shipment(number)
                else:
                    self._on_request()
                    started = True
                    self._cache[number] = self._upstream.get_shipment(number)
            except SafecubeError as error:
                self._cache[number] = error
            if started:
                self._on_result(number, self._cache[number])
        result = self._cache[number]
        if isinstance(result, SafecubeError):
            raise result
        return result


class LogisticsToolSession:
    """一次问答的只读外部能力、快照缓存和本地 Sandbox ETA 观察。"""

    def __init__(self, *, reader=None, mapping_loader=None, safecube=None, history=None, source_reader=False):
        # Neither Terminal nor HTTP may silently inherit a developer's Feishu identity or local
        # Sandbox fixture mappings. An explicitly injected legacy reader retains its old contract.
        self._reader = reader
        self._mapping_loader = (mapping_loader if mapping_loader is not None else
                                (load_sandbox_mapping if reader is not None and not source_reader else lambda: {}))
        self._source_reader = source_reader
        self._ledger_source = "Feishu Sheets" if reader is not None and not source_reader else "Imported ledger"
        self._rows = self._mapping = None
        self._ledger_fetched_at = None
        self._cancelled = Event()
        self._lock = Lock()
        self._feishu_reads = self._safecube_requests = 0
        self._item_offset, self._item_limit = 0, ITEM_LIMIT
        self._history = history if history is not None else EtaHistory()
        self._record_history = history is not None or safecube is None
        self._parsed, self._comparisons, self._history_failed = {}, {}, set()
        self._http_geometry_exported = set()
        self._http_geometry_points_left = _HTTP_ROUTE_POINTS_LIMIT
        self._external = _PerTurnSafecube(safecube, self._cancelled, self._count_safecube, self._observe_shipment)

    def _observe_shipment(self, number, result):
        """第一次实际请求后记录一次；二次消费同一原始快照不重复记账。"""
        if not isinstance(result, SafecubeError):
            self._parsed[number] = normalize_response(result)
        if not self._record_history:
            return
        try:
            if isinstance(result, SafecubeError):
                self._history.record_failure(number, error_kind=result.kind, http_status=result.http_status,
                                             error_code=_safe_business_code(result.code))
            else:
                self._comparisons[number] = self._history.record_and_changes(self._parsed[number])
        except ScheduleHistoryError:
            self._history_failed.add(number)

    def set_item_page(self, *, offset, limit):
        """在执行本轮工具前绑定可信的台账行分页，模型参数不控制页面大小。"""
        if type(offset) is not int or type(limit) is not int or offset < 0 or not 1 <= limit <= ITEM_LIMIT:
            raise ValueError("invalid item page")
        self._item_offset, self._item_limit = offset, limit

    def _items(self, items):
        return _item_summary(items, offset=self._item_offset, limit=self._item_limit)

    def cancel(self):
        self._cancelled.set()

    def stats(self):
        with self._lock:
            return ToolIO(self._feishu_reads, self._safecube_requests)

    def response_metadata(self, name, result):
        """从本轮缓存读取展示所需元数据；不请求网络，也不发给模型。"""
        shipments = result.get("shipments", ())
        numbers = ([result["sandbox_query_number"]] if result.get("sandbox_query_number") else
                   [row.get("sandbox_query_number") for row in shipments])
        details = {}
        for number in numbers:
            if number in details or number not in self._parsed or name in (SCHEDULE_TOOL, ETA_HISTORY_TOOL):
                continue
            snapshot = self._parsed[number]
            origin = snapshot["source"]
            details[number] = item = {
                "fetched_at": origin.get("fetched_at"),
                "data_updated_at": origin.get("carrier_updated_at"),
            }
            if name not in ("track_container", VESSEL_TOOL, TRACK_INVENTORY_TOOL, *_SHIPMENT_QUERIES):
                continue
            vessel = get_associated_vessel(snapshot)
            segments = []
            if number not in self._http_geometry_exported:
                self._http_geometry_exported.add(number)
                for segment in vessel["route_segments"][:_HTTP_ROUTE_SEGMENTS_LIMIT]:
                    if not (points_left := self._http_geometry_points_left):
                        break
                    path = segment["path"][:points_left]
                    segments.append({"route_type": segment["route_type"], "path": path})
                    self._http_geometry_points_left -= len(path)
            item.update({
                "ais_status": vessel["ais_status"], "ais_data_status": vessel["ais_data_status"],
                "ais_position": vessel["ais_position"], "container_position": vessel["container_position"],
                "vessel": vessel["vessel"], "vessel_role": vessel["vessel_role"],
                "route_segments": segments,
                "route_truncated": (len(segments) < len(vessel["route_segments"]) or
                                    any(len(a["path"]) < len(b["path"])
                                        for a, b in zip(segments, vessel["route_segments"]))),
            })
        return {"ledger_fetched_at": self._ledger_fetched_at, "ledger_source": self._ledger_source, "shipments": details}

    def _count_safecube(self):
        with self._lock:
            self._safecube_requests += 1

    def _ledger(self):
        if self._reader is None:
            raise LedgerUnavailable("source_required")
        if self._rows is None:
            # 缓存读取失败，避免同轮反复启动只读 CLI。
            if not self._source_reader:
                with self._lock:
                    self._feishu_reads += 1
            try:
                records = self._reader()
                if self._source_reader:
                    records, kind = records
                    self._ledger_source = {"xlsx": "XLSX upload", "csv": "CSV upload",
                                           "feishu": "Feishu Sheets", "demo": "Sandbox demo dataset"}[kind]
                    if kind == "feishu":
                        with self._lock:
                            self._feishu_reads += 1
                self._rows = list(records)
                self._ledger_fetched_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
            except FeishuError as error:
                self._rows = error
        if isinstance(self._rows, FeishuError):
            raise self._rows
        return self._rows

    def _maps(self):
        if self._mapping is None:
            self._mapping = self._mapping_loader()
        return self._mapping

    def _store(self, value):
        rows = self._ledger()
        matched = query_by_store(rows, value)
        if matched:
            return matched[0]["store"], None
        key = lookup_key(value)
        unique_names = {}
        for row in rows:
            store = row.get("store")
            normalized = lookup_key(store)
            if key and key in normalized:
                unique_names.setdefault(normalized, store)
        names = list(unique_names.values())
        return None, {"data_status": "ambiguous_store" if len(names) > 1 else "not_found",
                      "source": self._ledger_source, "candidate_stores": [_clip(n, 120) for n in names[:8]]}

    def _single(self, name, value):
        direct = lookup_key(value).upper()
        sandbox = direct if direct in SANDBOX_NUMBERS else self._maps().get(lookup_key(value))
        if not sandbox:
            return {"data_status": "unmapped", "source": "Safecube Sandbox", "simulated": True}
        selector = {"requested_number": value, "sandbox_query_number": sandbox}
        if name == ETA_HISTORY_TOOL:
            return {**self._history.changes(sandbox), **selector}
        if name == SCHEDULE_TOOL:
            fetch_error = None
            try:
                self._external.get_shipment(sandbox)
            except SafecubeError as error:
                fetch_error = {"kind": error.kind, "http_status": error.http_status,
                               "code": _safe_business_code(error.code)}
            if sandbox in self._history_failed:
                raise ScheduleHistoryError("本轮 ETA 观察没有写入历史。")
            data = dict(self._comparisons[sandbox] if sandbox in self._comparisons else self._history.changes(sandbox))
            if fetch_error:
                data.update(data_status="current_fetch_failed", fetch_error=fetch_error)
            elif not self._record_history:
                # Injected fixture without a history store is not a persisted current observation.
                data.update(data_status="current_not_recorded")
            elif not data.get("recorded_is_latest"):
                data.update(data_status="current_not_latest")
            return {**data, **selector}
        self._external.get_shipment(sandbox)
        snapshot = self._parsed[sandbox]
        history_saved = self._record_history and sandbox not in self._history_failed
        if name == VESSEL_TOOL:
            details = get_associated_vessel(snapshot)
            segments = details.pop("route_segments")
            details.update(route_segment_count=len(segments),
                           valid_route_point_count=sum(seam["valid_point_count"] for seam in segments))
        else:
            details = _tracking(snapshot, 0 if name == "get_eta" else 24)
        return {**details, **selector, "eta_history_saved": history_saved}

    def _join(self, name, value):
        function = _SHIPMENT_QUERIES[name]
        joined = function(value, records=self._ledger(), mapping=self._maps(), client=self._external)
        shipments = []
        for item in joined["shipments"][:BOX_LIMIT]:
            shipments.append({
                **_pick(item, ("ledger_container_number", "sandbox_query_number", "data_status", "matched_item_rows")),
                "tracking": _tracking(item["tracking"], 6) if item["tracking"] else None,
                "error": ({"kind": item["error"].get("kind"), "code": _safe_business_code(item["error"].get("code"))}
                          if item.get("error") else None),
            })
        return {"source": self._ledger_source + " + Safecube Sandbox", "simulated": True,
                "ledger_source": self._ledger_source,
                "eta_comparable_to_ledger": False, "data_status": joined["data_status"],
                **self._items(joined["items"]), "shipments": shipments,
                "shipments_truncated": len(joined["shipments"]) > BOX_LIMIT}

    def execute(self, name, value=None):
        """执行已校验的调用，并只返回模型需要的字段。"""
        try:
            if self._cancelled.is_set():
                return {"data_status": "error", "error": "tool_timeout"}
            if name not in SPECS or name in WORKSPACE_TOOL_NAMES:
                return {"data_status": "unknown_tool", "error": "unknown_tool"}
            if name == SUMMARY_TOOL:
                if value is not None:
                    return {"data_status": "invalid_arguments", "error": "invalid_arguments"}
                summary = get_ledger_summary(self._ledger())
                stores = summary["stores"]
                return {"source": self._ledger_source, "data_status": "ok", **summary,
                        "stores": [_clip(store, 120) for store in stores[:STORE_SUMMARY_LIMIT]],
                        "stores_truncated": len(stores) > STORE_SUMMARY_LIMIT}
            if name in ("track_container", "get_eta", VESSEL_TOOL, SCHEDULE_TOOL, ETA_HISTORY_TOOL):
                return self._single(name, value)
            if name in ("query_by_store", "track_store_shipments"):
                value, issue = self._store(value)
                if issue:
                    return issue
            if name in _SHIPMENT_QUERIES:
                return self._join(name, value)
            find = _LEDGER_QUERIES[name]
            rows = find(self._ledger(), value)
            return {"source": self._ledger_source, "data_status": "ok" if rows else "not_found",
                    "query": value, **self._items(rows)}
        except LedgerUnavailable as error:
            return {"data_status": error.status, "error": error.status}
        except FeishuError:
            return {"data_status": "error", "error": "feishu_read_failed"}
        except SandboxMappingError:
            return {"data_status": "error", "error": "sandbox_mapping_failed"}
        except ScheduleHistoryError:
            return {"data_status": "error", "error": "eta_history_failed",
                    "source": "Safecube Sandbox", "simulated": True}
        except SafecubeError as error:
            return {"data_status": "error", "error": "safecube_failed", "simulated": True,
                    "kind": error.kind, "http_status": error.http_status, "code": _safe_business_code(error.code)}
