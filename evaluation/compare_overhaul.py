"""Compare two reports from the identical synthetic live evaluation; no network access."""
import argparse
import json
from pathlib import Path

METRICS = (
    ("执行轮数", "executed", "int"), ("任务成功", "task_success", "int"),
    ("任务成功率", "task_success_rate", "%"), ("工具选择准确率", "tool_selection_accuracy", "%"),
    ("工具参数通过", "arguments_passes", "int"),
    ("业务事实错误率（含缺证或遗漏）", "business_fact_error_rate", "%"),
    ("出现无工具依据的已知标识符/日期的轮次", "contains_unsupported_known_fact", "int"),
    ("相关性通过", "answer_relevance_passes", "int"), ("简洁性通过", "concise_passes", "int"),
    ("展示契约通过", "evidence_projection_passes", "int"),
    ("故障注入后恢复", "fixture_recovery_success", "int"),
    ("工具调用失败率（排除注入故障）", "tool_failure_rate_excluding_injected", "%"),
    ("工具调用总计", "tool_calls", "int"), ("LLM 请求", "llm_requests", "int"),
    ("Token", "total_tokens", "int"), ("响应延迟 p50（毫秒）", "median_ms", "ms"),
    ("响应延迟 p95（毫秒）", "p95_ms", "ms"),
    ("不必要的外部调用（评测中阻断）", "safecube_requests_blocked", "int"),
)


def _fmt(v, typ):
    if v is None:
        return "—"
    if typ == "%":
        return f"{v * 100:.1f}%"
    return f"{round(v):,}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--output", type=Path)
    opts = parser.parse_args()
    b, c = (json.loads(p.read_text("utf-8")) for p in (opts.baseline, opts.candidate))
    if b["manifest_sha256"] != c["manifest_sha256"] or b["model"] != c["model"]:
        parser.error("The reports do not match the same frozen protocol and model.")
    if b["script_sha256"] != c["script_sha256"]:
        parser.error("The grader executable changed between runs.")
    before, after = ({item["id"]: item for item in report["results"]} for report in (b, c))
    if before.keys() != after.keys() or any(before[i].get("prompt") != after[i].get("prompt")
                                            and not (before[i].get("skipped") or after[i].get("skipped"))
                                            for i in before):
        parser.error("The two runs do not align on case ids and prompts.")
    report = [f"模型：`{b['model']}`；相同预冻结语料、评分程序及实测 Qwen 端点。只用人工合成企业数据。",
              f"基线：`{b['label']}`；重构：`{c['label']}`。", ""]
    for suite, title in (("all", "全部"), ("dev", "开发期"), ("holdout", "独立盲测")):
        if suite not in b["summary"] or suite not in c["summary"]:
            continue
        report += [f"## {title}", "", "| 指标 | 基线 | 重构 |", "|---|---:|---:|"]
        for name, key, typ in METRICS:
            report.append(f"| {name} | {_fmt(b['summary'][suite][key], typ)} | {_fmt(c['summary'][suite][key], typ)} |")
        report.append("")
    improved = [i for i in before if not before[i].get("success") and after[i].get("success")]
    regressed = [i for i in before if before[i].get("success") and not after[i].get("success")]
    unchanged_failed = [i for i in before if not before[i].get("success") and not after[i].get("success")]
    report += ["## 配对用例变化", "", f"- 转为通过：{', '.join(improved) or '无'}",
               f"- 退化：{', '.join(regressed) or '无'}", f"- 两版均未过：{', '.join(unchanged_failed) or '无'}", "",
               "合成数据故障注入只替代指定工具的一次本地读取；两组的模型调用都是真的。"
               "评测隔离 Safecube 与飞书网络，并另报被阻断的外部请求。"
               "单次配对是可复现试验，不是随机模型的总体置信区间；阈值和正则为可审计代理指标，不等同人类评分。", ""]
    result = "\n".join(report)
    if opts.output:
        opts.output.write_text(result, "utf-8")
    print(result)


if __name__ == "__main__":
    main()
