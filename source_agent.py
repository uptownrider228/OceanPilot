"""Bridge an explicit user edit to one scoped file revision or a Feishu proposal."""

from copy import deepcopy
import re

from internal_logistics import lookup_key
from source_catalog import LedgerUnavailable, SourceProblem


_EXPLICIT = re.compile(r"^(?:请|帮我|请帮我|please\s+)?\s*(?:把|将|更新|修改|更改|设定|设置|添加|新增|update\b|change\b|set\b|add\b)", re.I)
_INTRO = re.compile(r"^(?:我想|我需要|I want to\s+|I need to\s+)", re.I)
_SELECTOR = {"ledger": ("sku", "contract_number", "invoice_number", "loading_number", "ledger_container_number"),
             "tracker": ("container_number", "contract_number", "invoice_number", "loading_number")}
_SANDBOX = re.compile(r"(?:sandbox|沙盒|模拟)", re.I)


def _language(prompt, english, chinese):
    return chinese if re.search(r"[\u3400-\u9fff]", prompt) else english


def _in_prompt(value, prompt):
    value = str(value)
    if not value or len(value) > 180:
        return False
    left = r"(?<![A-Za-z0-9_-])" if value[0].isascii() and value[0].isalnum() else ""
    right = r"(?![A-Za-z0-9_-])" if value[-1].isascii() and value[-1].isalnum() else ""
    return re.search(left + re.escape(value) + right, prompt, re.I) is not None


def agent_mutation(profile, generation, prompt, change):
    """Never derive an edit value from model history, tool output, or an external sandbox."""
    if not isinstance(change, dict) or set(change) != {"purpose", "operation", "selector_field", "selector", "values"}:
        raise SourceProblem(422, "invalid_edit_intent", "Specify one exact source, record, and value for the edit.")
    purpose, operation, column, selector, values = (change[k] for k in ("purpose", "operation", "selector_field", "selector", "values"))
    if purpose not in _SELECTOR or operation not in ("update", "add") or not isinstance(values, dict) or not 1 <= len(values) <= 12:
        raise SourceProblem(422, "invalid_edit_intent", "Only a single explicit local record update or add is supported here.")
    if (not _EXPLICIT.search(_INTRO.sub("", prompt.strip())) or _SANDBOX.search(prompt) or
            any(type(value) not in (str, int, float) or not _in_prompt(value, prompt) for value in values.values())):
        raise SourceProblem(422, "explicit_values_required",
                            _language(prompt, "Specify an exact value and an explicit update. Safecube Sandbox values are never written to a business source.",
                                      "请明确提供要修改的记录及新值。不会把 Safecube 沙盒数据写入业务数据源。"))
    # Require an explicit field label near the write request; the model cannot change another
    # column just because its proposed value happens to occur somewhere in the user's text.
    aliases = {"eta": r"\bETA\b|预计到港", "transport_status": r"运输状态|物流状态|\b(?:transport\s+)?status\b",
               "product_name": r"品名|商品名称|产品名称|\bproduct(?: name)?\b", "quantity": r"数量|\bquantity\b",
               "quantity_unit": r"单位|\bunit\b", "store": r"门店|\bstore\b", "sku": r"\bSKU\b",
               "carrier": r"船公司|承运人|\bcarrier\b", "vessel": r"船名|\bvessel\b",
               "contract_number": r"合同|\bcontract\b", "invoice_number": r"发票|\binvoice\b",
               "loading_number": r"装柜编号|装柜号|\bloading (?:number|no|id)\b",
               "container_number": r"柜号|集装箱|\bcontainer\b",
               "ledger_container_number": r"柜号|集装箱|\bcontainer\b", "voyage_number": r"航次|\bvoyage\b",
               "pol": r"起运港|装货港|\bPOL\b", "pod": r"卸货港|目的港|\bPOD\b",
               "ledger_latest_eta": r"\bETA\b|预计到港", "ledger_original_eta": r"原始预计到港|original\s+ETA"}
    if any(field not in aliases or not re.search(aliases[field], prompt, re.I) for field in values):
        raise SourceProblem(422, "field_not_explicit", "Name each field you want to change.")
    if operation == "update" and (column not in _SELECTOR[purpose] or not isinstance(selector, str)
                                   or not _in_prompt(selector, prompt)):
        raise SourceProblem(422, "target_not_explicit", "Supply the exact record identifier in this request.")
    source = profile.find_source(purpose, generation)
    if source.kind == "feishu":
        if not profile.feishu_enabled:
            raise SourceProblem(404, "source_not_found", "This data source is not available.")
        if purpose != "tracker" or operation != "update" or column != "container_number" or len(values) != 1:
            raise SourceProblem(403, "feishu_update_scope", "A Feishu proposal can change only one mapped tracker ETA or status cell.")
        field, requested = next(iter(values.items()))
        proposal = profile.propose(source.id, selector, field, str(requested), generation=generation)
        return "confirmation_required", _language(prompt, "Review the exact change in the confirmation dialog. No cell has been written.",
                                                  "请在确认弹窗中核对本次修改。尚未写入任何单元格。"), proposal
    if operation == "add":
        action = {"action": "add", "values": deepcopy(values)}
    else:
        try:
            rows, _ = profile.read(purpose, generation)
        except LedgerUnavailable:
            raise SourceProblem(409, "source_changed", "The source changed or is no longer available.") from None
        matches = [r for r in rows if lookup_key(r.get(column)) == lookup_key(selector)]
        if len(matches) != 1:
            raise SourceProblem(409, "target_not_unique", "The identifier must match exactly one current row.")
        action = {"action": "update", "source_row": matches[0]["source_row"], "values": deepcopy(values)}
    revised = profile.edit(source.id, [action], generation=generation, expected_revision=source.revision)
    message = _language(prompt, f"Saved a new local file version (v{revised['revision']}). Download it from Data Sources. The original is unchanged.",
                        f"已保存本地文件新版本（v{revised['revision']}）。可在 Data Sources 下载，原文件保持不变。")
    return "ok", message, None
