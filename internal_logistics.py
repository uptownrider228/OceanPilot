"""按实际主台账表头规范化物料行，并提供本地查询。"""

from decimal import Decimal, InvalidOperation
from math import isfinite
import re
import unicodedata

from feature_flags import feishu_integration_enabled
from feishu_client import FeishuCliReader, FeishuError


class LedgerUnavailable(FeishuError):
    """Sanitized source availability state for the existing tool protocol."""

    def __init__(self, status):
        self.status = status
        super().__init__("The configured ledger is not available.")


REQUIRED_HEADERS = {
    "contract_number": "合同号/发票号",
    "sku": "SKU",
    "product_name": "中文品名",
    "quantity": "数量",
    "quantity_unit": "数量单位",
    "store": "目的门店",
    "ledger_container_number": "集装箱号",
}
OPTIONAL_HEADERS = {
    "ledger_original_eta": "原始预计到港时间",
    "ledger_latest_eta": "最新预计到港时间",
}
UNMATCHED_CONTAINERS = {"未匹配到合同号", "未匹配到装柜编号", "合同号重复，请核对"}
SHEET_ERRORS = {"#N/A", "#REF!", "#VALUE!", "#NAME?", "#DIV/0!", "#NUM!", "#NULL!", "#ERROR!"}


def _text(value):
    if isinstance(value, str):
        clean = value.strip()
        return clean if clean and clean.upper() not in SHEET_ERRORS else None
    if type(value) is int:
        return str(value)
    if type(value) is float and isfinite(value):
        return str(int(value)) if value.is_integer() else str(value)
    return None


def lookup_key(value):
    """比较时统一大小写、全角字符和空白，原始 SKU 不转成整数。"""
    value = _text(value)
    return " ".join(unicodedata.normalize("NFKC", value).split()).casefold() if value else ""


def _quantity(value):
    clean = _text(value)
    if clean is None:
        return None
    clean = unicodedata.normalize("NFKC", clean)
    if "," in clean and not re.fullmatch(r"[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?", clean):
        return None
    try:
        number = Decimal(clean.replace(",", ""))
    except InvalidOperation:
        return None
    if not number.is_finite() or not isfinite(float(number)):
        return None
    return int(number) if number == number.to_integral_value() else float(number)


def read_feishu_sheet(*, reader=None):
    """读取并规范化台账；保留物理行号，物料行即使相同也不擅自合并。"""
    if reader is None:
        if not feishu_integration_enabled():
            raise LedgerUnavailable("source_required")
        reader = FeishuCliReader.from_env()
    rows = reader.read_grid().rows
    if not rows or not any(_text(cell) for _, values in rows for cell in values):
        return []
    first, headers = rows[0]
    if first != 1:
        raise FeishuError("台账第一行不是表头，未按猜测读取。")
    names = [_text(header) for header in headers]
    if any(names.count(name) != 1 for name in REQUIRED_HEADERS.values()):
        raise FeishuError("台账必需表头缺失或重复，未按列位置猜测。")
    fields = {**REQUIRED_HEADERS, **OPTIONAL_HEADERS}
    indices = {key: names.index(name) for key, name in fields.items() if names.count(name) == 1}
    result = []
    for line, values in rows[1:]:
        def field(name):
            index = indices.get(name)
            return values[index] if index is not None and index < len(values) else None

        record = {key: _text(field(key)) for key in fields}
        if not any(record[key] for key in ("contract_number", "sku", "product_name", "store")):
            continue
        record["source_row"] = line
        record["quantity"] = _quantity(field("quantity"))
        if record["quantity"] is None and _text(field("quantity")) is not None:
            record["quantity_raw"] = _text(field("quantity"))
        if record["ledger_container_number"] in UNMATCHED_CONTAINERS:
            record["ledger_container_number"] = None
        result.append(record)
    return result


def _query(records, field, value):
    key = lookup_key(value)
    return [row for row in records if lookup_key(row.get(field)) == key] if key else []


def query_by_store(records, store):
    """返回门店下的物料行。"""
    return _query(records, "store", store)


def query_by_contract(records, contract):
    """返回合同下的全部物料行。"""
    return _query(records, "contract_number", contract)


def query_by_sku(records, sku):
    """按完整 SKU 查询，前导零参与匹配。"""
    return _query(records, "sku", sku)


def query_by_container(records, number):
    """按台账原柜号查询柜内物料，不使用沙盒映射后的编号。"""
    return _query(records, "ledger_container_number", number)


def _unique_values(records, field, *, excluded=()):
    seen = {lookup_key(value) for value in excluded}
    result = []
    for row in records:
        value = row.get(field)
        key = lookup_key(value)
        if key and key not in seen:
            seen.add(key)
            result.append(_text(value))
    return result


def get_unique_containers(records):
    """跳过空值及未匹配占位值，按首次出现顺序去重，保留原台账柜号。"""
    return _unique_values(records, "ledger_container_number", excluded=UNMATCHED_CONTAINERS)


def get_ledger_summary(records):
    """汇总完整规范化台账，统计非空唯一值而不是商品明细行数。"""
    rows = list(records)
    stores = _unique_values(rows, "store")
    return {
        "ledger_row_count": len(rows),
        "stores": stores,
        "store_count": len(stores),
        "contract_count": len(_unique_values(rows, "contract_number")),
        "unique_container_count": len(get_unique_containers(rows)),
        "unique_sku_count": len(_unique_values(rows, "sku")),
    }
