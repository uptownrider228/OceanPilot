"""把经校验的本轮工具事实呈现为可核对的 CLI 答案，不采用模型生成的业务数值。"""

import re

from agent_paging import ItemPage, parse_item_page
from agent_tools import INVENTORY_ITEMS_TOOL, INVENTORY_TOOL, SOURCE_STATUS_TOOL, TRACK_INVENTORY_TOOL


def _chinese_page_count(count):
    digits = "零一二三四五六七八九"
    if 0 <= count < 10:
        return digits[count]
    if 10 <= count < 20:
        return "十" + (digits[count - 10] if count > 10 else "")
    return str(count)


def render_answer(prompt, observations, *, scope, page: ItemPage | None = None, summary_fields=None,
                  cabinet_only=False, inventory_output=None):
    chinese = any("\u4e00" <= ch <= "\u9fff" for ch in prompt)
    page = page if page is not None else parse_item_page(prompt)

    def lang(zh, en):
        return zh if chinese else en

    def show(value):
        return str(value) if value is not None and value != "" else lang("未返回", "not available")

    def summary_lines(data):
        fields = set(summary_fields or ("stores", "contracts", "containers", "skus", "rows"))
        lines = [lang("**当前台账统计**", "**Current ledger summary**")]
        for name, key, zh, en in (
            ("stores", "store_count", "去重门店数", "Distinct stores"),
            ("contracts", "contract_count", "去重合同号数", "Distinct contract IDs"),
            ("containers", "unique_container_count", "去重柜号数", "Distinct container IDs"),
            ("skus", "unique_sku_count", "去重 SKU 数", "Distinct SKUs"),
            ("rows", "ledger_row_count", "台账行数", "Ledger rows"),
        ):
            if name in fields:
                lines.append(f"- {lang(zh, en)}：{show(data.get(key))}")
                if name == "stores":
                    stores = data.get("stores") or []
                    if stores:
                        lines.append(f"  - {lang('门店名称', 'Stores')}：{'、'.join(stores)}")
                    if data.get("stores_truncated"):
                        lines.append(lang(f"  - 仅列出前 {len(stores)} 个门店名称；门店数按全台账计算。",
                                          f"  - Showing only {len(stores)} store names; the total uses the full ledger."))
        if "contracts" in fields and data.get("business_reference_count"):
            count = data["business_reference_count"]
            lines.append(lang(f"- 未区分合同/发票的业务参考号：{count}（未计入合同号）",
                              f"- Untyped contract/invoice references: {count} (not counted as contracts)."))
        if "stores" in fields and re.search(r"海外|境外|\b(?:overseas|oversea|foreign|international)\b", prompt, re.I):
            lines.append(lang("口径：按台账记载的门店名称统计，未额外按国家或地区筛选。",
                              "Scope: recorded store names; this is not a country or region filter."))
        return lines

    def source_lines(data):
        status = data.get("workspace_status")
        entries = data.get("sources") or ()
        if status == "source_unavailable" and not entries:
            return [lang("本轮没能核实当前工作区的数据源状态；请刷新「数据源」后重试。",
                         "The workspace source state could not be verified. Refresh Data Sources and retry.")]
        if status == "not_connected" or not entries:
            return [lang("当前工作区没有已导入的内部数据源。可在「数据源」上传 XLSX 或 CSV。",
                         "No internal sources are imported in this workspace. Upload an XLSX or CSV from Data Sources.")]
        rows = [lang("**当前工作区的数据源**", "**Sources in the current workspace**")]
        purposes = {"ledger": lang("出运台账（By SKU）", "Shipment Ledger (By SKU)"),
                    "tracker": lang("集装箱追踪表（By Container）", "Container Tracker (By Container)")}
        kinds = {"xlsx": "XLSX", "csv": "CSV", "demo": "Sandbox Demo", "feishu": "Feishu Sheets"}
        fields = {
            "container_number": lang("柜号", "Container number"),
            "ledger_container_number": lang("柜号", "Container number"),
            "sku": "SKU", "product_name": lang("商品", "Products"),
            "contract_number": lang("合同号", "Contract number"),
            "invoice_number": lang("发票号", "Invoice number"),
            "contract_or_invoice_number": lang("合同／发票参考号", "Contract/invoice reference"),
            "loading_number": lang("装柜编号", "Loading reference"),
            "store": lang("门店", "Store"), "vessel": lang("船名", "Vessel"),
            "voyage_number": lang("航次", "Voyage"),
            "transport_status": lang("运输状态", "Transport status"),
            "eta": "ETA", "ledger_latest_eta": "ETA", "ledger_original_eta": "ETA",
            "quantity": lang("数量", "Quantity"), "quantity_unit": lang("计量单位", "Unit"),
            "carrier": lang("船公司", "Carrier"), "pol": "POL", "pod": "POD",
        }
        for entry in entries:
            name = purposes.get(entry.get("purpose"), lang("导入表格", "Imported spreadsheet"))
            kind = kinds.get(entry.get("kind"), lang("本地来源", "Local source"))
            available = entry.get("status") == "available"
            state = lang("已导入且可读", "imported and readable") if available else lang("已配置但当前不可读", "configured but unreadable")
            line = f"- {name} · {kind} · {state}"
            if available and type(entry.get("record_count")) is int:
                n = entry["record_count"]
                line += lang(f" · {n} 行记录", f" · {n} records")
            rows.append(line)
            labels = list(dict.fromkeys(fields[x] for x in entry.get("fields", ()) if x in fields))
            if available and labels:
                rows.append(f"  - {lang('有数据的字段', 'Populated fields')}：{'、'.join(labels)}")
            if available:
                mapped = set(entry.get("mapped_fields", ()))
                present = set(entry.get("fields", ()))
                blank = list(dict.fromkeys(label for key, label in fields.items() if key in mapped and
                                           key not in present and label not in labels))
                if blank:
                    rows.append(f"  - {lang('已映射但无可用值', 'Mapped but unpopulated')}：{'、'.join(blank)}")
        return rows

    def inventory_lines(data):
        fields = set(summary_fields or ("containers",))
        output = inventory_output or "summary"
        rows = []
        if data.get("workspace_status") == "partial":
            rows.append(lang("部分来源当前不可读，以下仅统计可用数据。", "Some sources are unreadable; only available records are counted."))
        if data.get("source") == "Sandbox demo dataset":
            rows.append(lang("**Sandbox 演示台账（模拟）**", "**Sandbox demo inventory (simulated)**"))
        if "containers" in fields:
            number = data.get("unique_container_count")
            if type(number) is int:
                rows.append(lang(f"当前导入的数据中有 **{number} 个集装箱**（按有效柜号去重）。",
                                 f"The current imports contain **{number} containers** (deduplicated by valid container number)."))
            if number == 0:
                rows.append(lang("已导入数据中没有可用的柜号。", "No usable container number is present in the imported data."))
            if output != "count":
                ids = data.get("containers") or []
                if ids:
                    rows.append(f"{lang('柜号', 'Container numbers')}：{'、'.join(ids)}")
                if data.get("containers_truncated"):
                    rows.append(lang("仅列出部分柜号；总数按全部可用记录计算。",
                                     "Only part of the container list is shown; the count uses all available records."))
        recorded_fields = fields.intersection({"eta", "status"})
        if recorded_fields:
            displayed = saved_rows(data, selected=recorded_fields)
            rows.extend(displayed or [lang("导入表格没有可用的所选状态或 ETA 字段。",
                                          "The imports do not provide the requested status or ETA values.")])
            if data.get("unique_container_count", 0) > len(data.get("saved_transport", ())):
                rows.append(lang("仅展示部分柜号的文件记录。", "Only some saved container records are shown."))
        if "vessels" in fields:
            count = data.get("vessel_count")
            rows.append(lang(f"导入文件中记录了 **{count} 艘船舶**（按船名去重，非实时）。",
                             f"The imported files list **{count} vessels** (unique names, not live data)."))
            if count == 0:
                rows.append(lang("当前表格没有可用的船名。", "No usable vessel name is present in the imported data."))
            if output != "count":
                for vessel in data.get("vessels") or ():
                    line = f"- {show(vessel.get('name'))}"
                    if voyages := vessel.get("voyage_numbers"):
                        line += f" · {lang('记录的航次', 'Recorded voyages')}：{'、'.join(voyages)}"
                    rows.append(line)
                if data.get("vessels_truncated"):
                    rows.append(lang("仅列出部分船舶。", "Only part of the vessel list is shown."))
        return rows

    def item_lines(data):
        total = data.get("matched_item_rows")
        raw_items = data.get("items", [])
        tool_offset = data.get("item_offset", 0)
        relative_start = page.offset - tool_offset
        # 新工具按请求发送切片；旧响应的预览只在确实覆盖该页时使用。
        items = raw_items[relative_start:relative_start + page.limit] if relative_start >= 0 else []
        if not items:
            if total and page.offset >= total:
                return [lang(f"第 {page.offset + 1} 行起没有商品记录（共 {total} 行）。",
                             f"No items from row {page.offset + 1} onward ({total} rows total).")]
            if total:
                return [lang("本次工具结果未包含所请求的商品页。", "The tool did not return this item page.")]
            return []
        lines = [
            f"- {index}. {show(item.get('sku'))} · {show(item.get('product_name'))} · "
            f"{show(item.get('quantity'))} {show(item.get('quantity_unit'))} · "
            f"{show(item.get('contract_number') or item.get('invoice_number') or item.get('contract_or_invoice_number'))} / {show(item.get('store'))} / "
            f"{show(item.get('ledger_container_number'))}"
            for index, item in enumerate(items, start=page.offset + 1)
        ]
        last = page.offset + len(items)
        if total is not None and last < total:
            limited = page.all_requested or (page.requested_limit is not None and page.requested_limit > page.limit)
            if limited:
                lines.append(lang(f"单次最多展示 {page.limit} 行商品明细。",
                                  f"At most {page.limit} item rows can be shown per response."))
            if page.offset == 0:
                count = _chinese_page_count(len(items))
                lines.append(lang(f"仅展示前{count}行商品明细（共 {total} 行）。",
                                  f"Showing the first {len(items)} of {total} matching item rows."))
            else:
                lines.append(lang(f"按台账顺序展示第 {page.offset + 1}–{last} 行（共 {total} 行）。",
                                  f"Showing ledger rows {page.offset + 1}–{last} of {total}."))
            lines.append(lang("可回复「下一页」继续。", 'Say "next page" to continue.'))
        elif page.offset:
            lines.append(lang(f"按台账顺序展示第 {page.offset + 1}–{last} 行；已到末页。",
                              f"Showing ledger rows {page.offset + 1}–{last}; this is the last page."))
        return lines

    def tracking(box, result):
        if not result:
            return [f"- `{show(box)}`：{lang('没有可用运输数据', 'no tracking data')}"]
        eta = result.get("eta") or {}
        header = [f"- `{show(box)}`"]
        if scope.displays("status"):
            header.append(f"{lang('状态', 'Status')} **{show(result.get('transport_status'))}**")
        if scope.displays("eta"):
            header.append(f"ETA **{show(eta.get('time'))}**")
        lines = [" · ".join(header)]
        if result.get("vessel") and scope.displays("vessel"):
            vessel = result["vessel"]
            lines.append(f"  - {lang('船名', 'Vessel')} {show(vessel.get('name'))} · IMO {show(vessel.get('imo'))}"
                         f" · {lang('航次', 'Voyage')} {show(vessel.get('voyage_number'))}")
        events = result.get("events") or []
        if events and "requested_number" in result and scope.displays("timeline"):
            actual = [e for e in events if e.get("time_kind") == "actual"]
            estimated = [e for e in events if e.get("time_kind") == "estimated"]
            selected = actual[-2:] + estimated[:2]
            selected += [e for e in events if e not in selected][:4 - len(selected)]
            kinds = {"actual": lang("实际", "Actual"), "estimated": lang("预计", "Estimated")}
            lines.append(f"  - {lang('运输节点', 'Events')}：{result['event_count']} · "
                         f"{lang('展示', 'Shown')} {len(selected)}")
            for event in selected:
                kind = kinds.get(event.get("time_kind"), lang("时间性质未确认", "Unconfirmed time type"))
                location = (event.get("location") or {}).get("name")
                lines.append(f"    - {kind} · {show(event.get('event_code'))} · {show(location)} · "
                             f"{show(event.get('event_at'))}")
        return lines

    def associated_vessel(box, data):
        lines = [f"- `{show(box)}` · {lang('关联船舶定位', 'Associated vessel position')}"]
        vessel = data.get("vessel") or data.get("ais_vessel") or {}
        if vessel:
            lines.append(f"  - {lang('船名', 'Vessel')} {show(vessel.get('name'))} · IMO {show(vessel.get('imo'))}"
                         f" · MMSI {show(vessel.get('mmsi'))} · {lang('航次', 'Voyage')} {show(vessel.get('voyage_number'))}")
            if data.get("vessel_role") != "ais_reported":
                role = {"planned": lang("计划关联", "planned assignment"),
                        "provider_list": lang("供应商船表", "provider list"),
                        "last_observed": lang("历史节点", "prior event")}.get(data.get("vessel_role"))
                if role:
                    lines.append(f"  - {lang('船舶来源', 'Vessel source')}：{role}")

        def position(label, value):
            if not value:
                return f"  - {label}：{lang('未返回', 'not available')}"
            return (f"  - {label}：{value['latitude']}, {value['longitude']}"
                    f" · {lang('位置更新', 'Position updated')} {show(value.get('updated_at'))}")

        lines.append(f"  - AIS {lang('状态', 'status')}：{show(data.get('ais_status'))}")
        lines.append(position(lang("船舶 AIS 坐标", "Vessel AIS coordinates"), data.get("ais_position")))
        lines.append(position(lang("承运商集装箱坐标（不是用来补齐 AIS）",
                                   "Carrier container coordinates (not an AIS fallback)"), data.get("container_position")))
        if data.get("route_segment_count"):
            lines.append(f"  - {lang('参考集装箱路线段（非 AIS 轨迹）', 'Reference shipment route segments (not an AIS track)')}"
                         f"：{data['route_segment_count']}")
        return lines

    def schedule_lines(name, box, data):
        local_only = name == "get_eta_history"
        lines = [f"- `{show(box)}` · " + (lang("本地 ETA 历史（未刷新）", "Local ETA history (not refreshed)")
                                           if local_only else lang("船期变化检查", "Schedule-change check"))]
        if data.get("data_status") == "current_not_recorded":
            return [*lines, lang("本轮没有写入新观察，未报告变化。", "No new observation was saved; no change is reported.")]
        if data.get("data_status") == "current_not_latest":
            return [*lines, lang("本轮观察已记录，但另一个更新的观察在历史中；未报告本轮差值。",
                                 "The poll was recorded, but another observation is newer; no delta is reported.")]
        if data.get("data_status") == "current_fetch_failed":
            error = data.get("fetch_error") or {}
            return [*lines, f"  - {lang('本轮刷新失败，没有新 ETA，未报告变化', 'Refresh failed; no current ETA or change')}"
                            f" ({show(error.get('http_status'))} / {show(error.get('code') or error.get('kind'))})"]
        if not data.get("history"):
            return [*lines, lang("没有保存的 ETA 观察。", "No saved ETA observations.")]
        rows = data["history"] if local_only else [data.get("latest"), data.get("previous")]
        labels = (lang("最近观察", "Latest observation"), lang("前一观察", "Previous observation"))
        for index, row in enumerate(rows):
            if not row:
                continue
            eta = row.get("eta") or {}
            label = f"#{index + 1}" if local_only else labels[index]
            status = row.get("data_status")
            value = (show(eta.get("time")) if status == "ok" else
                     lang("查询失败，未获得", "query failed, not available") if status == "error" else
                     lang("接口未返回数据", "no provider data"))
            lines.append(f"  - {label} `{show(row.get('query_number'))}`：ETA {value}"
                         f" · {lang('查询于', 'Queried')} {show(row.get('queried_at'))}"
                         f" · {lang('承运商数据更新', 'Carrier data updated')} {show(row.get('data_updated_at'))}"
                         f" · POD {show(row.get('pod_unlocode'))} · {lang('来源', 'Source')} {show(eta.get('source'))}")
        if local_only:
            if data.get("observation_count", 0) > len(rows):
                lines.append(lang(f"显示最近 {len(rows)} 条，共 {data['observation_count']} 条。",
                                  f"Showing the last {len(rows)} of {data['observation_count']} observations."))
            return lines
        result = data.get("comparison") or {}
        status, micros, reason = result.get("status"), result.get("delta_microseconds"), result.get("reason")
        if status in ("earlier", "delayed", "unchanged") and type(micros) is int:
            if status == "unchanged":
                lines.append(lang("  - 沙盒报告的 ETA 未变化。", "  - Reported Sandbox ETA is unchanged."))
            else:
                seconds, fraction = divmod(abs(micros), 1_000_000)
                hours, rest = divmod(seconds, 3600)
                minutes, seconds = divmod(rest, 60)
                suffix = f".{fraction:06d}".rstrip("0") if fraction else ""
                direction = lang("提前", "earlier") if status == "earlier" else lang("推迟", "later")
                lines.append(f"  - {lang('沙盒报告的 ETA', 'Reported Sandbox ETA')} {direction} "
                             f"{hours}h {minutes}m {seconds}{suffix}s")
        elif status == "insufficient_history":
            lines.append(lang("  - 历史不足，至少需要两次观察。", "  - At least two observations are needed."))
        else:
            descriptions = {
                "stage_7_new_voyage_boundary": "第七阶段开始了新航程",
                "missing_voyage_identity": "缺少最终航段船舶或航次证据",
                "different_voyage": "航程不同", "different_pod": "最终目的港不同",
                "different_eta_source_or_definition": "ETA 来源或定义不同",
                "unknown_eta_definition": "ETA 定义未确认",
                "sandbox_date_shift_ambiguous": "跨 UTC 日，沙盒日期平移可能造成表面变化",
                "older_provider_update": "供应商数据更新时间比先前观察更旧",
                "missing_eta": "至少一次观察没有 ETA",
                "latest_query_failed": "最近查询失败", "previous_query_failed": "前次查询失败",
                "latest_query_no_data": "最近查询无数据", "previous_query_no_data": "前次查询无数据",
            }
            lines.append(f"  - {lang('本次不比较', 'Not comparable')}：{lang(descriptions.get(reason, show(reason)), show(reason))}。")
        return lines

    def reconciliation(data):
        rows = []
        if data.get("reference_only"):
            rows.append(lang("找到的是「合同号/发票号」混合字段中的记录，原表未区分其类型。",
                             "Matches are in a combined contract/invoice field; the source does not identify which type."))
        filled = set()
        for issue in data.get("validation_issues", []):
            status = issue.get("status")
            if status == "filled":
                ref = issue.get("tracker") or {}
                identity = (issue.get("tracker_value"), ref.get("file"), ref.get("sheet"), ref.get("row"))
                if identity not in filled:
                    filled.add(identity)
                    number, file, sheet, row = identity
                    rows.append(lang(f"- 柜号 `{number}` 由「{file} / {sheet}」第 {row} 行补充，原表未修改。",
                                     f"- Container `{number}` was supplemented from {file} / {sheet}, row {row}; the original is unchanged."))
            if status not in ("conflict", "field_mismatch"):
                continue

            def origin(value):
                value = value or {}
                return f"{show(value.get('file'))} / {show(value.get('sheet'))} · {lang('行', 'row')} {show(value.get('row'))}"

            field = lang("集装箱号", "Container number") if issue.get("field") == "container_number" else issue.get("field")
            rows.append(f"- {lang('待核实', 'Needs review')} · {field}："
                        f"`{show(issue.get('ledger_value'))}` ({origin(issue.get('ledger'))}) / "
                        f"`{show(issue.get('tracker_value'))}` ({origin(issue.get('tracker'))})")
        if any(i.get("status") == "conflict" for i in data.get("validation_issues", [])):
            rows.append(lang("柜号冲突未自动选边，也未用争议柜号查询运输。",
                             "Conflicting numbers were not resolved or used for automatic tracking."))
        if any(i.get("status") == "ambiguous" for i in data.get("validation_issues", [])):
            rows.append(lang("关联不完整：追踪表中的已知柜号只代表所列门店或合同的运输记录，尚未确认哪些商品装在该柜内。",
                             "The link is incomplete: tracker numbers identify known shipments, not the box of each product."))
        if data.get("validation_issues_truncated"):
            rows.append(lang("其余核验明细见「数据源」。", "See Data Sources for more validation details."))
        if data.get("items_source_available") is False:
            rows.append(lang("当前导入数据没有可用的商品或 SKU 明细。",
                             "The current imports have no usable product or SKU detail."))
        elif data.get("known_box_without_items"):
            rows.append(lang("追踪表包含这个柜号，但当前没有已确认分配到该柜的商品明细。",
                             "The tracker includes this box, but no product rows are verified as assigned to it."))
        return rows

    def saved_rows(data, *, selected=None):
        wanted = {"vessel", "voyage", "eta", "status"} if selected is None else selected
        rows = []
        fields = (("vessel", "vessel", lang("船名", "Vessel")),
                  ("voyage", "voyage_number", lang("航次", "Voyage")),
                  ("eta", "eta", "ETA"), ("status", "transport_status", lang("状态", "Status")))
        for item in data.get("saved_transport", []):
            values = [f"{label} {show(item[key])}" for kind, key, label in fields if kind in wanted and item.get(key)]
            if values:
                rows.append(f"- {show(item.get('container_number'))} · "
                            f"{lang('上传文件记录（非实时）', 'Uploaded record (not live)')} · {' · '.join(values)}")
        return rows

    lines, seen, sandbox = [], set(), False
    timeline_boxes = {data.get("requested_number", "").casefold() for name, _, data in observations
                      if name == "track_container" and data["data_status"] == "ok"}
    for name, arguments, data in observations:
        label = next(iter(arguments.values()), "")
        state = data["data_status"]
        key = (name, label.casefold())
        if key in seen:
            continue
        seen.add(key)
        if name == SOURCE_STATUS_TOOL and state == "ok":
            lines.extend(source_lines(data))
            continue
        if state in ("source_required", "source_access_lost", "source_unavailable", "source_changed"):
            if state == "source_required":
                if name in {INVENTORY_TOOL, INVENTORY_ITEMS_TOOL, TRACK_INVENTORY_TOOL}:
                    lines.append(lang("当前工作区没有已导入的内部表格，暂无可核实的导入记录。可在「数据源」上传 XLSX 或 CSV。",
                                      "No internal spreadsheets are imported, so there is no workspace inventory to verify. Upload an XLSX or CSV from Data Sources."))
                else:
                    lines.append(lang("请先在 **数据源** 上传 XLSX / CSV 台账；可以只上传商品级或集装箱级表格。",
                                      "Upload an XLSX or CSV in **Data Sources**. A product ledger or a container tracker is enough."))
            else:
                lines.append(lang("当前台账不可读取或已更换。请在 **Data Sources** 刷新或重新连接后重试。",
                                  "The selected ledger is unavailable or changed. Refresh or reconnect it in **Data Sources** and retry."))
            continue
        if name == INVENTORY_TOOL and state == "ok":
            lines.extend(inventory_lines(data))
            continue
        if name == INVENTORY_ITEMS_TOOL:
            count = data.get("matched_item_rows", 0)
            if state == "items_source_unavailable":
                lines.append(lang("当前工作区没有可用的商品明细，无法核实这些柜子装了什么。可上传包含商品与柜号关联的 By SKU 台账。",
                                  "This workspace has no usable item details to verify these containers’ contents. You can import a By SKU ledger linking items to containers."))
            elif count > 0:
                lines.append(lang(f"已找到 **{count} 行**确认关联到集装箱的商品明细。",
                                  f"Found **{count} item rows** with a verified container assignment."))
                lines.extend(item_lines(data))
            else:
                lines.append(lang("当前有商品数据，但没有可确认分配到这些柜子的商品行。",
                                  "Item data is present, but no rows are verified as allocated to these containers."))
            if data.get("items_unassigned_count"):
                n = data["items_unassigned_count"]
                lines.append(lang(f"另有 {n} 行商品未确认柜号或存在冲突，未计入柜内商品。",
                                  f"{n} unassigned or disputed item rows were not counted as container contents."))
            continue
        if name == TRACK_INVENTORY_TOOL:
            rows = data.get("shipments") or ()
            if not rows:
                lines.append(lang("已导入的表格没有可用于追踪的柜号，因此未查询外部运输位置。",
                                  "The imports have no usable container number, so no external location was queried."))
            for item in rows:
                number, state = item.get("ledger_container_number"), item.get("data_status")
                options = {
                    "unmapped": lang("只有台账柜号；当前只接入 Sandbox，未取得外部位置。",
                                     "Imported number only; there is no external location available in Sandbox."),
                    "link_conflict": lang("柜号关联存在冲突，未自动追踪。", "The container link is disputed; not tracked automatically."),
                    "ambiguous_voyage": lang("存在多航次记录，未自动选择其中一个。", "Multiple voyages were recorded; none was chosen automatically."),
                    "sandbox_not_configured": lang("当前 Sandbox 未配置，未取得外部位置。",
                                                   "Sandbox is not configured, so no external location was retrieved."),
                    "no_data": lang("Sandbox 未返回可用位置。", "Sandbox returned no usable location."),
                    "error": lang("Sandbox 查询失败，未取得位置。", "The Sandbox request failed; no location was retrieved."),
                }
                actual = item.get("tracking")
                if state != "ok" or not actual:
                    lines.append(f"- `{show(number)}`：{options.get(state, lang('未取得可用运输数据。', 'No usable transport data.'))}")
                    sandbox = sandbox or bool(item.get("sandbox_query_number"))
                    continue
                sandbox = True
                lines.extend(tracking(number, actual))
                position = actual.get("container_position") or {}
                if (scope.displays("timeline") and type(position.get("latitude")) in (int, float) and
                        type(position.get("longitude")) in (int, float)):
                    lat, lon = position["latitude"], position["longitude"]
                    lines.append(lang(f"  - 沙盒集装箱坐标（非船舶 AIS）：{lat}, {lon}",
                                      f"  - Sandbox container coordinates (not vessel AIS): {lat}, {lon}"))
                events = [event for event in actual.get("events", ()) if event.get("time_kind") == "actual"
                          and (event.get("location") or {}).get("name")]
                if events and scope.displays("timeline"):
                    event = events[-1]
                    lines.append(lang(f"  - 沙盒最后一个已记录的实际节点：{event['location']['name']} · {show(event.get('event_at'))}",
                                      f"  - Last actual event in the Sandbox sample: {event['location']['name']} · {show(event.get('event_at'))}"))
            lines.extend(saved_rows(data))
            if data.get("shipments_truncated"):
                lines.append(lang("仅追踪本次可显示的部分柜号；可指定其他柜号查询。",
                                  "Only some containers were checked in this response; you can request another number explicitly."))
            continue
        lines.extend(reconciliation(data))
        if state == "items_source_unavailable":
            continue
        if name == "get_ledger_summary" and state == "ok":
            lines.extend(summary_lines(data))
        elif state in ("not_found", "empty_ledger"):
            lines.append(f"- **{label}**：{lang('没有找到匹配的台账记录。', 'No matching ledger records.')}")
        elif state == "ambiguous_store":
            choices = " / ".join(data.get("candidate_stores", []))
            lines.append(f"{lang('请确认门店', 'Please confirm the store')}：{choices}")
        elif data.get("simulated"):
            sandbox = sandbox or ("shipments" not in data or any(s.get("sandbox_query_number") for s in data["shipments"]))
            if name in ("track_associated_vessel", "check_schedule_changes", "get_eta_history"):
                if state == "unmapped":
                    lines.append(f"- `{label}`：{lang('没有可用的 Sandbox 编号映射。', 'No Sandbox number mapping.')}")
                elif name == "track_associated_vessel":
                    lines.extend(associated_vessel(label, data))
                else:
                    lines.extend(schedule_lines(name, label, data))
                continue
            if name == "get_eta" and label.casefold() in timeline_boxes:
                continue  # 同一快照的 ETA 已随时间线显示。
            if "shipments" in data:
                if not data["shipments"]:
                    count = data.get("matched_item_rows", 0)
                    lines.append(lang(f"**{label}** · 已找到 {count} 行商品记录，但没有可核实的集装箱号，未调用外部接口。",
                                      f"**{label}** · Found {count} item rows but no verified container number; no external request was made."))
                for item in data["shipments"]:
                    if item.get("data_status") == "unmapped":
                        lines.append(f"- `{show(item.get('ledger_container_number'))}`："
                                     + lang("台账柜号已知；当前仅接入 Sandbox，未获取该柜运输数据。",
                                            "The imported ID is known; no transport data is available in Sandbox for this box."))
                    else:
                        lines.extend(tracking(item.get("ledger_container_number"), item.get("tracking")))
                if data.get("items_without_container") and data["shipments"]:
                    lines.append(lang("部分商品行未确认柜号。", "Some product lines have no confirmed container."))
                lines.extend(saved_rows(data))
                if data.get("shipments_truncated"):
                    lines.append(lang("仅展示部分柜号。", "Only some containers are shown."))
            else:
                lines.extend(tracking(data.get("requested_number", label), data if state == "ok" else None))
        elif name in ("get_eta", "track_container") and data.get("saved_transport"):
            lines.extend(saved_rows(data))
            lines.append(lang("这里是台账记录，未从 Sandbox 获取该柜实时运输数据。",
                              "These are uploaded records; no external tracking was retrieved for this container."))
        else:
            lines.extend(saved_rows(data))
            boxes = "、".join(data.get("containers", []))
            lines.append(f"**{label}** · {lang('台账柜号', 'Ledger containers')}：{show(boxes)}")
            if data.get("unique_containers", 0) > len(data.get("containers", [])):
                lines.append(lang("仅展示部分柜号。", "Only some containers are shown."))
            only_boxes = re.search(r"(?<!不)(?:只|仅)(?:需|需要)?(?:列出?|看|给出|显示)?\s*(?:台账)?(?:集装箱号|柜号)"
                                   r"|\b(?:only|just)\s+(?:(?:list|show|give)\s+)?(?:the\s+)?"
                                   r"(?:ledger\s+)?container\s+(?:numbers?|ids?)\b", prompt, re.I)
            show_items = not cabinet_only and (
                not only_boxes or re.search(r"商品|货品|物料|\b(?:items?|products?)\b", prompt, re.I))
            if not show_items and "unique_containers" in data:
                lines.append(f"{lang('去重柜号数', 'Distinct container IDs')}：{data['unique_containers']}")
            if show_items:
                if "matched_item_rows" in data:
                    lines.append(f"{lang('匹配商品行', 'Matched item rows')}：{data['matched_item_rows']}")
                lines.extend(item_lines(data))
    if sandbox:
        lines.insert(0, lang("**Safecube Sandbox（沙盒模拟，不代表真实运输）**",
                             "**Safecube Sandbox — simulated, not actual transport.**"))
    return "\n".join(lines)
