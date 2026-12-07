"""Compare frozen real-Qwen outcomes; score presentation separately from correctness."""
import argparse
import json
from pathlib import Path

FIELDS = (
    ("执行轮次", "executed"), ("任务结果通过", "outcomes_passed"), ("内部/运输业务结果通过", "business_outcomes_passed"),
    ("自然问答通过", "direct_outcomes_passed"), ("业务证据检查通过", "workflow_evidence_passed"),
    ("输出规范（独立指标）", "strict_format_behavior_passed"), ("工具行为（独立指标）", "tool_behavior_passed"),
    ("呈现组件检查通过", "presentation_passed"), ("明确错误或未证实陈述轮次", "explicit_wrong_or_unverified_claims"),
    ("缺失用户所问事实轮次", "missing_requested_answer_facts"), ("注入超时后完整恢复", "injected_and_recovered"),
    ("已保存 Sandbox 样本联动通过", "sandbox_replay_outcomes_passed"), ("非预期工具错误", "unplanned_tool_failures"),
    ("非预期工具错误率", "unplanned_tool_failure_rate"), ("工具调用次数", "tool_calls"),
    ("Qwen 请求数", "model_requests"), ("实际 Token", "tokens"),
    ("p50 耗时（ms）", "median_ms"), ("p95 耗时（ms）", "p95_ms"), ("Qwen HTTP 错误", "provider_errors"),
)
DENOMINATORS = {
    "outcomes_passed": "executed", "business_outcomes_passed": "business_cases", "direct_outcomes_passed": "direct_cases",
    "workflow_evidence_passed": "executed", "strict_format_behavior_passed": "executed", "tool_behavior_passed": "executed",
    "presentation_passed": "executed", "injected_and_recovered": "injected_case_count",
    "sandbox_replay_outcomes_passed": "sandbox_replay_cases",
}


def fmt(values, key):
    result = values[key]
    if result is None:
        return "—"
    if key in DENOMINATORS:
        return f"{result}/{values[DENOMINATORS[key]]}"
    if key.endswith("_rate"):
        return f"{100*result:.1f}%"
    return f"{round(result):,}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    parser.add_argument("--output", type=Path)
    options = parser.parse_args()
    before, after = (json.loads(p.read_text("utf-8")) for p in (options.before,options.after))
    comparable = ("model","manifest_sha256","grader_sha256","sandbox_only_replay_provenance")
    if any(before[key] != after[key] for key in comparable):
        parser.error("different model, manifest, grader or Sandbox responses")
    old, new = ({r["id"]:r for r in run["results"]} for run in (before,after))
    if old.keys() != new.keys() or any(old[i].get("prompt") != new[i].get("prompt") and
                                     not (old[i].get("skipped") or new[i].get("skipped")) for i in old):
        parser.error("the paired report requires identical case ids and prompts")
    report = ["# OceanPilot 自主 Agent 冻结评测", "",
              f"原版 {before['build']} 对候选 {after['build']}；真实 {after['model']} Native Tool Calling。",
              "两版使用相同的合成企业记录、评分程序、并发配置及仓库公开 Sandbox 应答存档；无物流 API 出站，无真实业务表格或飞书请求。", ""]
    for key,title in (("all","全量"),("dev","开发集"),("holdout","独立保留集")):
        if key not in before["summaries"] or key not in after["summaries"]:
            continue
        report += [f"## {title}", "", "| 指标 | 原版 | 候选 |", "|---|---:|---:|"]
        for name,field in FIELDS:
            report.append(f"| {name} | {fmt(before['summaries'][key],field)} | {fmt(after['summaries'][key],field)} |")
        report.append("")
    improved = [i for i in old if not old[i].get("outcome_pass") and new[i].get("outcome_pass")]
    regressed = [i for i in old if old[i].get("outcome_pass") and not new[i].get("outcome_pass")]
    unresolved = [i for i in old if not old[i].get("outcome_pass") and not new[i].get("outcome_pass")]
    report += ["## 配对差异", "", f"- 改善：{', '.join(improved) or '无'}", f"- 退化：{', '.join(regressed) or '无'}",
               f"- 均未通过：{', '.join(unresolved) or '无'}", "",
               "正则是可审计代理指标，不代替人审。额外成功的合适工具不影响业务结果得分；工具错误及显示格式另列。"
               "注入故障判定和 Sandbox 供应商样本回放不等同实时外部运输测试。"
               "单次配对不提供模型稳定性置信区间。", ""]
    text = "\n".join(report)
    if options.output:
        options.output.write_text(text,"utf-8")
    print(text)


if __name__ == "__main__":
    main()
