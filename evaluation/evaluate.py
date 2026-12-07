"""Independent natural-language evaluation: checked answers on synthetic workbooks only."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re
import statistics
from tempfile import TemporaryDirectory

from agent_loop import LogisticsAgent
from evaluation.fixtures import sources
from llm_config import load_model_registry
from source_catalog import SourceCatalog
from source_workspace import DynamicWorkspace


_ROOT = Path(__file__).parent
_CODES = re.compile(r"(?<![A-Z0-9])[A-Z]{4}[0-9]{7}(?![A-Z0-9])")
_STAMP = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")


def includes(actual, wanted):
    if isinstance(wanted, dict):
        return isinstance(actual, dict) and all(key in actual and includes(actual[key], value)
                                               for key, value in wanted.items())
    if isinstance(wanted, list):
        return isinstance(actual, list) and all(any(includes(a, value) for a in actual) for value in wanted)
    return actual == wanted


def actual_matches(observation, expected):
    value = observation.result
    return includes(value, expected)


def score(case, turn):
    accepted = {case["tool"], *case.get("alternates", ())}
    calls = [call for call in turn.calls if call.name in accepted]
    observations = [observation for observation in turn.observations if observation.tool in accepted]
    selected = bool(calls)
    arguments = any(includes(call.arguments, case.get("args", {})) for call in calls)
    answer = case.get("answer", ())
    answer_ok = all(str(word).casefold() in turn.text.casefold() for word in answer)
    if not includes(turn.tool_io.__dict__, {"safecube_requests": int(bool(case.get("external")))}):
        answer_ok = False
    evidence = json.dumps([item.result for item in turn.observations], ensure_ascii=False)
    unsupported = sorted(set(_CODES.findall(turn.text) + _STAMP.findall(turn.text)) -
                         set(_CODES.findall(evidence) + _STAMP.findall(evidence)))
    expected = case.get("matches", {})
    match = any(actual_matches(observation, expected) for observation in observations)
    if case.get("all_fields"):
        match = match and all(any(o.arguments.get("field") == f and actual_matches(o, expected)
                                  for o in observations) for f in case["all_fields"])
    hard = {"error", "out_of_scope", "unregistered_tool", "invalid_arguments", "internal_error", "tool_failed",
            "tool_timeout", "timeout", "page_target_mismatch", "unverified_container"}
    failing = sum(call.status in hard for call in turn.calls)
    return {
        "id": case["id"], "profile": case["profile"], "set": case["set"], "critical": case.get("critical", False),
        "prompt": case["prompt"], "status": turn.status, "text": turn.text,
        "success": bool(selected and arguments and match and answer_ok and not unsupported and not failing),
        "tool_selection": selected, "argument_accuracy": arguments, "answer_accuracy": answer_ok and match,
        "unsupported_identifiers_or_dates": unsupported,
        "tool_failures": failing, "tool_calls": len(turn.calls),
        "tool_trace": [{"name": c.name, "status": c.status, "arguments": c.arguments, "summary": c.result} for c in turn.calls],
        "safecube_requests": turn.tool_io.safecube_requests, "llm_requests": turn.llm_requests,
        "llm_http": turn.llm_http_status, "llm_error_code": turn.llm_error_code,
        "elapsed_ms": turn.elapsed_ms, "total_tokens": turn.usage.total_tokens if turn.usage else 0,
        "expected": {"tool": case["tool"], "args": case.get("args", {}), "matches": expected},
    }


def summarize(results):
    n = len(results)
    calls = sum(r["tool_calls"] for r in results)
    failures = sum(r["tool_failures"] for r in results)
    latency = sorted(r["elapsed_ms"] for r in results)
    return {
        "cases": n, "success": sum(r["success"] for r in results),
        "key_cases": sum(r["critical"] for r in results),
        "key_success": sum(r["critical"] and r["success"] for r in results),
        "tool_selection_accuracy": sum(r["tool_selection"] for r in results) / max(1, n),
        "argument_accuracy": sum(r["argument_accuracy"] for r in results) / max(1, n),
        "answer_accuracy": sum(r["answer_accuracy"] for r in results) / max(1, n),
        "unsubstantiated_container_dates": sum(bool(r["unsupported_identifiers_or_dates"]) for r in results),
        "tool_failure_rate": failures / max(1, calls),
        "median_ms": round(statistics.median(latency)) if latency else None,
        "p95_ms": latency[max(0, (95 * n + 99) // 100 - 1)] if latency else None,
        "tokens": sum(r["total_tokens"] for r in results),
        "safecube_requests": sum(r["safecube_requests"] for r in results),
        "holdout_success": sum(r["set"] == "holdout" and r["success"] for r in results),
        "holdout_cases": sum(r["set"] == "holdout" for r in results),
        "fresh_holdout_success": sum(r["set"] == "fresh_holdout" and r["success"] for r in results),
        "fresh_holdout_cases": sum(r["set"] == "fresh_holdout" for r in results),
        "strict_failures": [r["id"] for r in results if not r["success"]],
    }


def cases():
    records = []
    for filename, kind in (("queries.jsonl", "regression"), ("holdout.jsonl", "holdout"),
                           ("acceptance_holdout.jsonl", "fresh_holdout")):
        path = _ROOT / filename
        if path.exists():
            records.extend({**json.loads(line), "set": kind} for line in path.read_text("utf-8").splitlines() if line.strip())
    return records


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True, help="send only synthetic queries to the configured model")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--cases", nargs="*")
    parser.add_argument("--jobs", type=int, default=4, choices=range(1, 9))
    options = parser.parse_args()
    selected = [x for x in cases() if not options.cases or x["id"] in options.cases]
    registry = load_model_registry()
    from llm_client import verify_model
    # A real SDK native-call verification is required before the corpus. Credentials never leave the SDK.
    verify_model(registry, registry.default_id)
    registry.mark_verified(registry.default_id)
    with TemporaryDirectory(prefix="oceanpilot-core-evaluation-") as cache:
        source_catalog = SourceCatalog(cache, feishu_enabled=False)
        # Each source scenario is a separate visitor; no user or browser storage is accessed.
        profiles = {scenario: sources(source_catalog, scenario) for scenario in {c["profile"] for c in selected}}

        def run(case):
            profile = profiles[case["profile"]]
            workspace = DynamicWorkspace(profile, profile.generation)
            agent = LogisticsAgent(registry, tool_factory=workspace.tool_session, workspace_aware=True,
                                   dynamic_queries=True, capture_evidence=True)
            try:
                return score(case, agent.ask(case["prompt"]))
            finally:
                agent.close()
                workspace.close()

        with ThreadPoolExecutor(max_workers=options.jobs) as executor:
            report = list(executor.map(run, selected))
    result = {"model": registry.default_id, "data": "synthetic, no enterprise spreadsheets",
              "summary": summarize(report), "cases": report}
    options.output.parent.mkdir(parents=True, exist_ok=True)
    options.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), "utf-8")
    print(json.dumps(result["summary"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
