"""Paired real-model baseline against the preserved original OceanPilot worktree.

Run eight unchanged synthetic cardinality/list prompts against 0.7.5; Safecube
and Feishu are blocked by the benchmark. Score the legacy equivalent native
tools against the SAME expected business evidence as the dynamic evaluator.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re
import statistics
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

# This fixture module imports no product code. The tested baseline enters
# sys.path before any runtime imports below; do not import the new evaluator.
if __package__:
    from .fixtures import sources
else:
    from fixtures import sources


_CASES = Path(__file__).with_name("queries.jsonl")
_PAIR_IDS = ("01", "02", "03", "04", "05", "06", "07", "08")
_COORD = re.compile(r"\b[A-Z]{4}\d{7}\b|\b\d{4}-\d\d-\d\d\b")
_HARD = frozenset({"error", "invalid_arguments", "out_of_scope", "tool_failed", "tool_timeout",
                   "page_target_mismatch", "timeout", "unknown_tool", "unregistered_tool"})
_EQUIVALENT = {"get_ledger_summary", "get_container_inventory"}


def _evaluate(case, turn):
    expected, field = case["matches"], case["args"]["field"]
    allowed = _EQUIVALENT if field == "container_number" else {"get_ledger_summary"}
    relevant = [call for call in turn.calls if call.name in allowed]
    observations = [observation for observation in turn.observations if observation.tool in allowed]
    result_key = ("unique_container_count" if field == "container_number" else "store_count")
    target = expected.get("value", expected.get("value_count"))
    grounded = any(item.result.get("data_status") == "ok" and item.result.get(result_key) == target
                   for item in observations)
    text_ok = all(str(word).casefold() in turn.text.casefold() for word in case["answer"])
    output_without_evidence = sorted(set(_COORD.findall(turn.text)) -
                                     set(_COORD.findall(json.dumps([result.result for result in turn.observations]))))
    failing = sum(call.status in _HARD for call in turn.calls)
    zero_external = turn.tool_io.safecube_requests == 0 and turn.tool_io.feishu_reads == 0
    good_args = any(not call.arguments for call in relevant)
    return {
        "id": case["id"], "profile": case["profile"], "prompt": case["prompt"],
        "expected": {"field": field, "value": target, "answer": case["answer"]},
        "status": turn.status, "text": turn.text,
        "success": bool(relevant and good_args and grounded and text_ok and zero_external and not failing
                        and not output_without_evidence),
        "tool_selection": bool(relevant),
        "argument_accuracy": good_args,
        "answer_accuracy": grounded and text_ok and zero_external,
        "unsupported_identifiers_or_dates": output_without_evidence,
        "tool_failures": failing, "tool_calls": len(turn.calls),
        "tool_trace": [{"name": call.name, "status": call.status, "arguments": call.arguments,
                        "summary": call.result} for call in turn.calls],
        "safecube_requests": turn.tool_io.safecube_requests, "feishu_requests": turn.tool_io.feishu_reads,
        "llm_requests": turn.llm_requests, "elapsed_ms": turn.elapsed_ms,
        "total_tokens": turn.usage.total_tokens if turn.usage else 0,
    }


def _summarize(rows):
    n = len(rows)
    latencies = sorted(row["elapsed_ms"] for row in rows)
    calls = sum(row["tool_calls"] for row in rows)
    return {
        "cases": n, "success": sum(row["success"] for row in rows),
        "tool_selection_accuracy": sum(row["tool_selection"] for row in rows) / n,
        "argument_accuracy": sum(row["argument_accuracy"] for row in rows) / n,
        "answer_accuracy": sum(row["answer_accuracy"] for row in rows) / n,
        "unsubstantiated_container_dates": sum(bool(row["unsupported_identifiers_or_dates"]) for row in rows),
        "tool_failure_rate": sum(row["tool_failures"] for row in rows) / max(1, calls),
        "median_ms": round(statistics.median(latencies)), "p95_ms": latencies[(95 * n + 99) // 100 - 1],
        "tokens": sum(row["total_tokens"] for row in rows),
        "safecube_requests": sum(row["safecube_requests"] for row in rows),
        "feishu_requests": sum(row["feishu_requests"] for row in rows),
        "failed_ids": [row["id"] for row in rows if not row["success"]],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-dir", type=Path, required=True)
    parser.add_argument("--config-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--jobs", type=int, choices=range(1, 7), default=3)
    parser.add_argument("--live", action="store_true", required=True)
    args = parser.parse_args()
    sys.path.insert(0, str(args.baseline_dir.resolve()))
    from agent_loop import LogisticsAgent
    from llm_client import verify_model
    from llm_config import load_model_registry
    from safecube_client import SafecubeClient, SafecubeError
    from source_catalog import SourceCatalog
    from source_workspace import DynamicWorkspace

    cases = [row for line in _CASES.read_text("utf-8").splitlines() if line.strip()
             and (row := json.loads(line))["id"] in _PAIR_IDS]
    assert tuple(case["id"] for case in cases) == _PAIR_IDS
    registry = load_model_registry(args.config_dir / ".env", args.config_dir / "llm_models.local.json")
    candidate = registry.candidate()
    assert candidate.model == "qwen3.8-flash"
    verify_model(registry, registry.default_id)
    registry.mark_verified(registry.default_id)

    with TemporaryDirectory(prefix="oceanpilot-baseline-synthetic-") as temp, patch.object(
        SafecubeClient, "from_env", side_effect=SafecubeError("disabled_in_eval", "Only internal counts are evaluated.")):
        catalog = SourceCatalog(temp, feishu_enabled=False)
        profiles = {scenario: sources(catalog, scenario) for scenario in {case["profile"] for case in cases}}

        def run(case):
            profile = profiles[case["profile"]]
            workspace = DynamicWorkspace(profile, profile.generation)
            agent = LogisticsAgent(registry, tool_factory=workspace.tool_session,
                                   workspace_aware=True, capture_evidence=True)
            try:
                return _evaluate(case, agent.ask(case["prompt"]))
            finally:
                agent.close()
                workspace.close()

        with ThreadPoolExecutor(max_workers=args.jobs) as executor:
            rows = list(executor.map(run, cases))
    summary = _summarize(rows)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps({
        "version": "0.7.5", "model": candidate.model,
        "data": "synthetic; tools scored on equivalent legacy operations with the same business answer key",
        "summary": summary, "cases": rows}, ensure_ascii=False, indent=2), "utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
