"""Render only observed query facts, never a model's unaudited numeric prose."""

import re

from agent_answer import render_answer
from agent_tools import TRACK_INVENTORY_TOOL


LABELS = {
    "container_number": ("集装箱", "Containers"), "reported_container_number": ("原始柜号", "Reported container number"), "sku": ("SKU", "SKUs"),
    "product_name": ("商品名称", "Product name"), "quantity": ("商品数量", "Quantity"),
    "unit": ("单位", "Unit"), "store": ("门店", "Stores"), "store_name": ("门店名称", "Store name"),
    "store_id": ("门店编号", "Store ID"), "contract_number": ("合同号", "Contract number"),
    "invoice_number": ("发票号", "Invoice number"), "contract_or_invoice_number": ("合同／发票参考号", "Contract/invoice reference"),
    "loading_number": ("装柜编号", "Loading reference"), "booking_number": ("订舱号", "Booking"),
    "bill_of_lading_number": ("提单号", "Bill of lading"), "carrier": ("承运人", "Carrier"),
    "forwarder": ("货代", "Forwarder"), "vessel_name": ("船名", "Vessel"), "voyage_number": ("航次", "Voyage"),
    "port_of_loading": ("起运港", "POL"), "port_of_discharge": ("卸货港", "POD"),
    "etd": ("ETD", "ETD"), "eta": ("台账 ETA", "Recorded ETA"),
    "eta_original": ("初始 ETA", "Original ETA"), "eta_latest": ("台账最新 ETA", "Latest recorded ETA"),
    "ata": ("ATA", "ATA"), "atd": ("ATD", "ATD"), "transport_status": ("台账运输状态", "Recorded transport status"),
    "data_updated_at": ("数据更新时间", "Updated at"), "shipment_date": ("出运日期", "Shipment date"),
}


def render_canonical(prompt, observations, *, scope):
    zh = bool(re.search(r"[\u3400-\u9fff]", prompt))
    lang = lambda ch, en: ch if zh else en
    unitsep = "、" if zh else ", "
    lines, external = [], []

    def label(field):
        if not field:
            return lang("记录", "Records")
        return LABELS.get(field, (field, field))[int(not zh)]

    def val(value):
        if value is None:
            return "—"
        if isinstance(value, dict):
            if value.get("store_name") or value.get("store_id"):
                return " / ".join(str(value[key])[:180] for key in ("store_name", "store_id") if value.get(key))
            return " · ".join(f"{label(k)}: {val(v)}" for k, v in list(value.items())[:4])
        return str(value)[:220]

    def origin(ref):
        ref = ref or {}
        row = ref.get("row")
        return " / ".join(str(x)[:160] for x in (ref.get("file"), ref.get("sheet"),
            lang(f"第 {row} 行", f"row {row}") if row is not None else None) if x)

    def quantity(d):
        units = d.get("quantity_by_unit", {})
        return unitsep.join(f"{val(v)} {val(k)}" for k, v in units.items())

    for name, args, data in observations:
        status = data.get("data_status")
        if name not in {"query_records", "aggregate_records", "inspect_data_sources", "reconcile_records"}:
            if status == "error":
                lines.append(lang("本轮外部查询失败，未报告运输结果。", "The external query failed; no transport result is reported."))
            else:
                external.append((name, args, data))
            continue
        if name == "inspect_data_sources":
            sources = data.get("sources", [])
            if sources:
                lines.append(lang("**当前工作区数据源**", "**Current workspace sources**"))
                for source in sources:
                    ident = source.get("sheet_name") or source.get("name") or source.get("kind")
                    purpose = {"ledger": "By SKU", "tracker": "By Container"}.get(source.get("purpose"), "")
                    count = source.get("record_count")
                    detail = (lang(f"{count} 行", f"{count} rows") if count is not None else
                              lang("当前不可读取", "currently unreadable"))
                    lines.append(f"- {val(ident)} · {purpose} · {detail} · v{val(source.get('revision'))}")
                    if available := source.get("available_fields"):
                        lines.append(f"  - {lang('有值', 'Available')}: {unitsep.join(map(label, available))}")
                    if empty := source.get("empty_fields"):
                        lines.append(f"  - {lang('已映射但为空', 'Mapped but empty')}: {unitsep.join(map(label, empty))}")
                continue
        if data.get("business_source") == "Sandbox demo dataset":
            lines.append(lang("**Sandbox 演示台账（模拟）**", "**Sandbox demo ledger (simulated)**"))
        if data.get("partial"):
            lines.append(lang("部分来源不可读，结果仅覆盖可读取的表格。", "Some sources are unreadable; results cover the readable sheets only."))
        if status not in ("ok", "ambiguous_relationship"):
            field = data.get("field") or args.get("field")
            if not field and len(data.get("projection", ())) == 1:
                field = data["projection"][0]
            errors = {
                "no_sources": lang("当前工作区尚未导入业务表，可在「数据源」上传 XLSX 或 CSV。",
                                   "No business sheets are imported. Add an XLSX or CSV in Data Sources."),
                "source_required": lang("当前没有这项查询所需的业务数据。", "No business data is available for this query."),
                "source_unavailable": lang("当前表格不可读取，未报告业务结果。", "The selected data is unreadable; no business result is reported."),
                "source_not_found": lang("当前数据版本没有所选的工作表。", "The selected worksheet is not present in this version."),
                "field_missing": lang(f"当前查询范围内，「{label(field)}」字段未映射。", f"{label(field)} is not mapped in the requested scope."),
                "field_empty": lang(f"「{label(field)}」列已映射，但当前匹配范围内没有有效值。",
                                    f"{label(field)} is mapped, but no valid values are present in the selected records."),
                "no_matches": lang("在当前数据版本中没有找到匹配记录。", "No matching records in the current data version."),
                "invalid_arguments": lang("查询参数未通过校验，未生成业务结论。", "The query parameters were invalid; no business conclusion was generated."),
                "internal_error": lang("本轮内部查询出错，未报告业务结果。", "The internal query failed; no business result is reported."),
            }
            lines.append(errors.get(status, lang("当前查询没有可核实的业务结果。", "No verified result is available for this query.")))
            continue
        if status == "ambiguous_relationship":
            lines.append(lang("当前字段的关联关系存在歧义；不按猜测补齐或分配货物。", "The linkage is ambiguous; no assignment was guessed."))
        if name == "aggregate_records":
            metric = data.get("metric")
            field = data.get("field")
            if data.get("groups") is not None and args.get("group_by"):
                if not data["groups"]:
                    lines.append(lang("没有可展示的分组。", "No groups returned."))
                for group in data["groups"]:
                    rendered = quantity(group) if metric == "sum" else val(group.get("value"))
                    if metric == "list_distinct" and group.get("values"):
                        rendered = unitsep.join(map(val, group["values"]))
                    lines.append(f"- {val(group.get('group'))}：{rendered or '—'}")
            elif metric == "sum":
                lines.append(f"**{lang('按单位汇总', 'Totals by unit')}**：{quantity(data) or '—'}")
            elif metric == "list_distinct":
                values = data.get("values", [])
                lines.append(f"**{label(field)}** ({val(data.get('value_count', data.get('value')))}): "
                             f"{unitsep.join(map(val, values)) if values else '—'}")
            elif data.get("value") is not None:
                lines.append(f"**{label(field)} · {lang('去重数量', 'Distinct count') if metric == 'distinct_count' else lang('实际行数', 'Row count')}**：**{val(data['value'])}**")
            if data.get("unknown_unit_rows") or data.get("missing_quantity_rows"):
                lines.append(lang("缺少数量或单位的行未计入合计。", "Rows without a quantity or unit were excluded."))
            if data.get("ambiguous_quantity_rows") or data.get("conflicting_quantity_rows"):
                lines.append(lang("重复或冲突事实未计入已确认合计。", "Unresolved overlaps or conflicts were excluded from confirmed totals."))
            if data.get("count_bounds"):
                lines.append(f"{lang('可能范围', 'Possible range')}: {val(data['count_bounds'])}")
            if data.get("truncated") or data.get("groups_truncated"):
                lines.append(lang("本轮仅展示部分结果，计数基于完整匹配范围。", "Results are partially displayed; counts use the full matching scope."))
        elif name == "query_records":
            if any(f in ("eta", "eta_original", "eta_latest", "transport_status") for f in data.get("projection", ())):
                lines.append(lang("**以下为上传表格的记录，非实时运输信息。**", "**Records from uploaded files, not live transport data.**"))
            lines.append(lang(f"匹配 {val(data.get('matched_rows'))} 条记录。", f"Matched {val(data.get('matched_rows'))} records."))
            missing_fields = {"field_missing": lang("未映射", "not mapped"),
                              "field_empty": lang("已映射但没有可用值", "mapped, with no usable values"),
                              "ambiguous_relationship": lang("关联未确认", "assignment unverified")}
            states = data.get("field_status", {})
            for key in data.get("projection", ()):
                if states.get(key) in missing_fields:
                    lines.append(f"- {label(key)}：{missing_fields[states[key]]}。")
            for row in data.get("records", ()):
                fields = [f"{label(k)}: {val(row[k])}" for k in data.get("projection", ()) if row.get(k) is not None]
                if not fields:
                    continue
                provenance = origin(row.get("source_ref"))
                supplement = origin(row.get("container_source_ref"))
                lines.append(f"- {' · '.join(fields)}" + (f" · {provenance}" if provenance else "") +
                             (f" · {lang('关联出处', 'Link source')}: {supplement}" if supplement and supplement != provenance else ""))
            if data.get("next_offset") is not None:
                lines.append(lang("仅展示本页；可继续问「下一页」。", "This is one page; you can ask for the next page."))
        elif name == "reconcile_records":
            lines.append(lang(f"跨表核验：{data.get('issues_total', 0)} 条待核对或补充事项。", f"Cross-check: {data.get('issues_total', 0)} issues or supplements."))
            for issue in data.get("issues", ()):
                state = issue.get("status", "")
                tone = {"conflict": lang("冲突", "Conflict"), "field_mismatch": lang("字段不一致", "Field mismatch"),
                        "ambiguous": lang("关联不明确", "Uncertain link"), "filled": lang("有证据的补充", "Evidence-backed supplement")}
                lines.append(f"- {tone.get(state, state)} · {label(issue.get('field'))}："
                             f"{val(issue.get('ledger_value'))} ({origin(issue.get('ledger'))}) / "
                             f"{val(issue.get('tracker_value'))} ({origin(issue.get('tracker'))})")
    if external:
        lines.append(render_answer(prompt, external, scope=scope, cabinet_only=any(
            tool == TRACK_INVENTORY_TOOL for tool, _, _ in external)))
    return "\n".join(filter(None, lines)) or lang("本轮没有可报告的数据。", "There is no reportable data for this turn.")
