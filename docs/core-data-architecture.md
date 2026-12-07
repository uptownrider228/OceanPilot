# OceanPilot · 本地数据与查询架构

## 设计边界

只导入本地 XLSX / CSV。不同访客仍按原 HttpOnly Cookie 和资料目录隔离。飞书在线功能保持关闭，不回退到任何开发者台账。Safecube 仍仅用于明确的 Sandbox 查询，不能把外部模拟 ETA 写入业务文件。

公开产品资料只作为数据设计参考：例如 [Conterminal 的逐列导入映射](https://www.conterminal.com/support/knowledge-base/bring-in-a-container-tracker) 和 [Terminal49 对运输单号、柜号及历史航次的说明](https://help.terminal49.com/articles/9956513976-how-to-initiate-shipment-tracking-on-terminal49)。OceanPilot 不接入这些供应商，也不假设使用相同内部架构。

## 数据流

```text
XLSX/CSV 原件
  → 发现 Sheet、表头、有效行和预览
  → 每张选中 Sheet 各自确认映射
  → 一次校验、原子提交同批变更
  → 规范化来源快照（保留商品行与运输记录的粒度）
  → 确定性筛选 / 计数 / 汇总 / 核验
  → 原生模型工具调用 → 仅展示当前工具证据
```

旧网页运行时会根据自然语言规则先决定要开放哪些专用工具；将“表格涉及到”误识别成具体门店时，模型即使选对统计工具，仍会被拒绝。新网页运行时始终向业务模式提供同一组有界只读查询操作，不再用门店词形将其排除。通用聊天仍走原独立分支；历史测试及兼容入口可使用原来的工具，实现保留在基线和兼容代码中。

| 模块 | 职责 |
|---|---|
| `source_files.py` | 限量解析、工作表发现、表头/粒度推荐、独立映射、原件和版本化导出 |
| `source_catalog.py` / `source_routes.py` | 同批提交、会话代际、工作区隔离，原子读取已生效的整个来源版本；映射复用必须匹配表头结构 |
| `source_business.py` | 在保留各自粒度的情况下做有证据的跨来源关系、冲突及运输记录核验 |
| `data_query.py` | 纯 Python 查询计算；字段允许列表、规范化投影、去重、分组、分页、精确十进制汇总 |
| `query_protocol.py` / `canonical_agent_notes.py` | Native Function Calling Schema，结构校验、仅用于选择工具的来源能力上下文 |
| `agent_loop.py` / `canonical_answer.py` | 有界调用与一次瞬态失败恢复、结构化状态、最终业务事实只从实际工具结果组织 |
| `source_tools.py` / `source_workspace.py` | 同一轮绑定相同快照；独立 Safecube 外部调用及现有地图、时间轴、产品表格投影 |

## 查询协议

| 工具 | 参数与约束 |
|---|---|
| `inspect_data_sources` | `{}`。返回当前来源、粒度、版本、映射、有值/空字段和读取状态；用于用户询问实际导入情况，不依赖自报 |
| `query_records` | 必须给 `fields`。可给 `scope`、`source_ids`、`filters`、`offset`、`limit`；代理输出每页最多 18 行，返回可核验的下一页偏移 |
| `aggregate_records` | `metric: count | distinct_count | list_distinct | sum`。后 3 个需要 `field`，`sum` 仅数量，按计量单位分别计算；可给 `group_by`（最多两列）、范围、筛选及展示上限 |
| `reconcile_records` | 可传 `field`、`value`、`source_ids`、`limit`；可不筛选，或按一个字段查看核验项。带 `value` 时必须给 `field` |
| 保留独立运输工具 | `track_container`、`get_eta`、`track_associated_vessel`、`track_workspace_containers`、船期变化及历史；仅在请求相应的外部状态或本地历史时提供 |

内部工具范围：`all`（默认工作区）、`products`、`containers`、`tracker`、`monitoring`（只查显式选择的监控目标）。过滤最多八个、以 AND 合并：`eq`、`in`、`is_empty`、`is_not_empty`、`gte`、`lte`，后两者适用于有明确类型的值。没有任意表达式、文件访问或执行入口。

- **血缘**：已保存规范字段、原表及列名、物理行列、来源和导入版本。读时保留原件与规范化 JSON 独立。自定义字段可保留、编辑、导出或忽略；通用 Agent 字段限于标准词汇。
- **标识**：SKU／门店编号按文本保留前导零；装柜/提单/合同/发票均为不同字段。门店按明确 ID 或可核实的名称别名统一，无法把编号与名称可靠对应时保留不确定性。按柜号统计与辨认航次是两个操作。
- **关联**：重用确定性校验，不按工作表顺序取第一条，不把商品量附加到运输汇总行。模糊链接不强行分配，不同单位不直接相加；跨来源可疑重复从已确认总量中排除并报告。相同柜号不同航次保留原记录。
- **版本/失败**：新文件先校验再替换，未选取的旧来源保持原样；有效替换导致旧会话和缓存失效。正常数据状态分别表示未导入、不可读、工作表不在当前范围、字段未映射、字段有映射但为空、无匹配、关联歧义及冲突。请求边界、日志及重试不回显凭据。

## 评测与回退

`evaluation/fixtures.py` 全为合成资料，`queries.jsonl`、`holdout.jsonl`、`acceptance_holdout.jsonl` 给出结构化预期。命令 `.venv/bin/python -B -m evaluation.evaluate --live --output /path/report.json` 使用当前模型进行真实 Native Tool Calling；包含一个明确指定的公开 Sandbox 验收柜号。评测统计工作完成、工具选择、参数、结构化事实匹配、用户文本必要证据、未获证据支持的柜号或日期、调用失败、延迟和 Token。匹配是明示断言，不是普遍幻觉率结论。实时物流使用独立路径，未经明确授权不以真实客户文件做在线验收。

本地 Git 基线为 `oceanpilot-core-refactor-base`，开发分支为 `refactor/core-data-architecture`。没有远程推送；凭证、浏览器资料和导入原件不纳入 Git。新后端 API 版本为 `0.8.0`，旧 Uvicorn 进程不会热更新；切换代码不会自动重启正在使用的服务或清除现有内存聊天。
