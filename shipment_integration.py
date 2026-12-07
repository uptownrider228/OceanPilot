"""将飞书物料行与 Safecube 沙盒快照关联；不写飞书、不计算真实延误。"""

from collections import Counter
from contextlib import ExitStack
import json
from pathlib import Path

from internal_logistics import (
    get_unique_containers, lookup_key, query_by_contract, query_by_store, read_feishu_sheet,
)
from logistics_tools import track_container
from safecube_client import SANDBOX_NUMBERS, SafecubeClient, SafecubeError


class SandboxMappingError(Exception):
    """本地沙盒映射的格式或取值有误。"""


def _checked_mapping(mapping):
    if not isinstance(mapping, dict):
        raise SandboxMappingError("柜号映射必须是 JSON 对象：台账柜号 → 官方沙盒号。")
    result = {}
    for internal, sandbox in mapping.items():
        key = lookup_key(internal)
        if not isinstance(internal, str) or not key or not isinstance(sandbox, str) or sandbox not in SANDBOX_NUMBERS:
            raise SandboxMappingError("映射只能指向官方沙盒编号，且柜号不可为空。")
        if key in result and result[key] != sandbox:
            raise SandboxMappingError("同一台账柜号配置了冲突的沙盒编号。")
        result[key] = sandbox
    return result


def load_sandbox_mapping(path=None):
    """载入独立的柜号映射；无映射的柜跳过，不把它直接发送给 Safecube。"""
    path = Path(path or Path(__file__).with_name("sandbox_container_map.json"))
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise SandboxMappingError("读取沙盒柜号映射失败。") from None
    return _checked_mapping(raw)


def _error_details(error):
    return {"kind": error.kind, "http_status": error.http_status, "code": error.code}


def _fetch_snapshots(numbers, client):
    """只查唯一的沙盒号；一柜失败不影响其他柜，查询结果不跨次缓存。"""
    results = {}
    calls = 0
    if not numbers:
        return results, calls
    with ExitStack() as stack:
        if client is None:
            try:
                client = stack.enter_context(SafecubeClient.from_env())
            except SafecubeError as error:
                return {n: ("error", None, _error_details(error)) for n in numbers}, calls
        for n in numbers:
            try:
                calls += 1
                snapshot = track_container(n, client=client)
            except SafecubeError as error:
                results[n] = ("error", None, _error_details(error))
            else:
                results[n] = (snapshot["data_status"], snapshot, None)
    return results, calls


def _join(query_type, value, finder, *, records, reader, mapping, client):
    records = list(read_feishu_sheet(reader=reader) if records is None else records)
    matches = finder(records, value)
    containers = get_unique_containers(matches)
    ids_by_key = {lookup_key(number): number for number in containers}
    items = [
        {**item, "shipment_ref": ids_by_key.get(lookup_key(item.get("ledger_container_number")))}
        for item in matches
    ]
    items_per_container = Counter(item["shipment_ref"] for item in items)
    checked = (load_sandbox_mapping() if mapping is None else _checked_mapping(mapping)) if containers else {}
    sandbox_by_container = {n: checked.get(lookup_key(n)) for n in containers}
    sandbox_numbers = list(dict.fromkeys(n for n in sandbox_by_container.values() if n))
    fetched, calls = _fetch_snapshots(sandbox_numbers, client)
    shipments = []
    for n, sandbox_number in sandbox_by_container.items():
        state, tracking, error = fetched[sandbox_number] if sandbox_number else ("unmapped", None, None)
        shipments.append({
            "shipment_ref": n,
            "ledger_container_number": n,
            "sandbox_query_number": sandbox_number,
            "association": "sandbox_demo_mapping" if sandbox_number else None,
            "data_status": state,
            "matched_item_rows": items_per_container[n],
            "tracking": tracking,
            "error": error,
        })
    statuses = Counter(shipment["data_status"] for shipment in shipments)
    if not records:
        status = "empty_ledger"
    elif not items:
        status = "not_found"
    elif not statuses["ok"]:
        status = "no_tracking"
    elif statuses["ok"] == len(shipments) and not items_per_container[None]:
        status = "ok"
    else:
        status = "partial"
    return {
        "data_status": status,
        "query": {"type": query_type, "value": value},
        "source": {
            "internal": "Feishu Sheets",
            "external": {"provider": "Safecube", "environment": "sandbox", "simulated": True},
            "eta_comparable_to_ledger": False,
        },
        "summary": {
            "matched_item_rows": len(items), "unique_containers": len(containers),
            "items_without_container": items_per_container[None], "external_requests": calls,
            "tracked": statuses["ok"], "no_data": statuses["no_data"],
            "unmapped": statuses["unmapped"], "failed": statuses["error"],
        },
        "items": items,
        "shipments": shipments,
    }


def track_store_shipments(store, *, records=None, reader=None, mapping=None, client=None):
    """按门店关联物料和沙盒追踪；不改飞书。可注入已读台账以复用同一次读取。"""
    return _join("store", store, query_by_store, records=records, reader=reader, mapping=mapping, client=client)


def track_contract_shipments(contract, *, records=None, reader=None, mapping=None, client=None):
    """按合同关联一票下的所有柜；每个沙盒号在本次查询中最多请求一次。"""
    return _join("contract", contract, query_by_contract, records=records, reader=reader, mapping=mapping, client=client)
