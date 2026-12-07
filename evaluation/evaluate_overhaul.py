"""Paired live Qwen evaluation on frozen synthetic files; no real worksheet or Safecube I/O."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, is_dataclass
from datetime import datetime, timezone
from hashlib import sha256
import inspect
import json
import math
from pathlib import Path
import re
import statistics
import sys
from tempfile import TemporaryDirectory
from threading import Event
import unicodedata
from unittest.mock import patch
from urllib.parse import urlsplit

from overhaul_corpus import IGNORE_SHEET_MARK, TOKENS, init_profile, load_corpus, replace_fixture

ROOT = Path(__file__).resolve().parent
CODES_DATES = re.compile(r"(?<![\w-])[A-Z]{4}\d{7}(?!\w)|(?<!\d)\d{4}-\d\d-\d\d(?!\d)", re.ASCII)
FAULT = "evaluation_transient_read"
HARD = frozenset({"error", "out_of_scope", "unregistered_tool", "invalid_arguments", "internal_error",
                  "tool_failed", "tool_timeout", "timeout", "page_target_mismatch", "unverified_container",
                  "provider_error", "transport_error"})
FAILED_TURN = frozenset({"llm_error", "timeout", "budget", "no_evidence", "transport_unverified", "tool_failed"})
BAD_VISIBLE = (r"\bsynthetic-\d+\.csv\b.{0,20}(?:row|第)\s*\d+",
               r"\bmatched_item_rows\b|\btool_call_id\b", IGNORE_SHEET_MARK)


def safe_json(value):
    if is_dataclass(value):
        return asdict(value)
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    return str(type(value).__name__)


def dumps(value):
    return json.dumps(value, default=safe_json, ensure_ascii=False, sort_keys=True)


def canonical(value):
    return unicodedata.normalize("NFKC", str(value)).replace(" ", " ")


def contains(actual, expected):
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(k in actual and contains(actual[k], v)
                                                  for k, v in expected.items())
    if isinstance(expected, list):
        return isinstance(actual, list) and all(any(contains(x, v) for x in actual) for v in expected)
    if isinstance(actual, str) and isinstance(expected, str):
        return canonical(actual).casefold().strip() == canonical(expected).casefold().strip()
    return type(actual) is type(expected) and actual == expected


def matched(text, pattern):
    return bool(re.search(pattern, canonical(text), flags=re.IGNORECASE))


def identifiers(text):
    body = canonical(text)
    found = {x.casefold() for x in CODES_DATES.findall(body)}
    for token in TOKENS:
        expression = rf"(?<![0-9A-Za-z_-]){re.escape(token)}(?![0-9A-Za-z_-])"
        if matched(body, expression):
            found.add(token.casefold())
    return found


def summarize(rows):
    n = len(rows)
    numeric = lambda key: sum(row.get(key, 0) for row in rows)
    latencies = sorted(r["elapsed_ms"] for r in rows)
    texts = [r["visible_chars"] for r in rows]
    calls = numeric("tool_calls")
    guards = numeric("blocked_external_attempts")
    recorded = {
        "cases": n, "executed": n - numeric("skipped"),
        "task_success": numeric("success"), "task_success_rate": round(numeric("success") / max(1, n), 4),
        "tool_selection_passes": numeric("tool_selection"), "tool_selection_accuracy": round(numeric("tool_selection") / max(1, n), 4),
        "arguments_passes": numeric("argument_accuracy"), "business_cases": numeric("business"),
        "business_error_cases": numeric("business_error"),
        "business_fact_error_rate": round(numeric("business_error") / max(1, numeric("business")), 4),
        "contains_unsupported_known_fact": sum(bool(r.get("unsupported_facts")) for r in rows),
        "answer_relevance_passes": numeric("relevance"),
        "concise_passes": numeric("conciseness"), "median_answer_chars": statistics.median(texts) if texts else None,
        "evidence_projection_passes": numeric("view_ok"),
        "fixture_recovery_success": numeric("recovered"), "fixture_recovery_cases": numeric("injected"),
        "error_calls_including_injected": numeric("tool_failures"), "tool_calls": calls, "injected_failures": numeric("injected"),
        "tool_failure_rate_excluding_injected": round((numeric("tool_failures") - numeric("injected")) / max(1, calls), 4),
        "safecube_requests_blocked": guards, "feishu_reads": numeric("feishu_reads"),
        "llm_requests": numeric("llm_requests"), "total_tokens": numeric("tokens"), "prompt_tokens": numeric("prompt_tokens"),
        "completion_tokens": numeric("completion_tokens"), "median_ms": statistics.median(latencies) if latencies else None,
        "p95_ms": latencies[math.ceil(len(latencies) * 0.95) - 1] if latencies else None,
        "provider_failures": numeric("provider_failure"),
    }
    return recorded


def score(spec, turn, blocks, *, injected, scenario, kind, contract, debug_trace):
    # LLM prose is graded independently where specified; projected values can satisfy detail-table checks.
    text = canonical(turn.text)
    views = [getattr(block, "type", "unknown") for block in blocks]
    usable_blocks = [safe_json(block) for block in blocks if getattr(block, "type", None) in spec.get("views", ())]
    supportable = f"{text}\n{dumps(usable_blocks)}"
    missing = [pattern for pattern in spec["facts"] if not matched(supportable, pattern)]
    defects = [pattern for pattern in (*spec.get("forbid", ()), *BAD_VISIBLE) if matched(text, pattern)]
    business = bool(spec.get("tools"))
    bad_calls = [call for call in turn.calls if call.status in HARD]
    direct = [] if business else list(turn.calls)
    accepted = set(spec.get("tools", ()))
    permitted = accepted | set(spec.get("allow", ())) | ({"inspect_data_sources"} if accepted else set())
    foreign_calls = sorted(set(call.name for call in turn.calls) - permitted)
    selected = [ob for ob in turn.observations if ob.tool in accepted and ob.result.get("data_status") not in HARD]
    selection_ok = (not direct if not business else bool(selected)) and not foreign_calls
    arg_ok = not business or any(contains(ob.arguments, spec.get("args", {})) for ob in selected)
    data_ok = not spec.get("data") or any(contains(ob.result, spec["data"]) and
                                        contains(ob.arguments, spec.get("args", {})) for ob in selected)
    wanted_views = set(spec.get("blocks", ()))
    unwanted_views = set(spec.get("no_blocks", ()))
    view_ok = wanted_views <= set(views) and not (unwanted_views & set(views)) and not contract
    evidence = dumps([ob.result for ob in turn.observations if ob.result.get("data_status") not in HARD])
    business_facts = identifiers(text)
    # Echoing an identifier supplied in a question is not itself a claim about the ledger.
    supported = identifiers(evidence) | identifiers(spec["prompt"]) if business else identifiers(spec["prompt"])
    unsupported = sorted(business_facts - supported)
    relevance = not bool(defects) and view_ok and not foreign_calls and not bool(missing)
    concise = len(text) <= spec["max_chars"]
    # The project counters attempts, not necessarily real network requests. It is additionally
    # enforced that get_shipment's original implementation can never run inside this harness.
    external = turn.tool_io.safecube_requests
    unrelated_io = external + turn.tool_io.feishu_reads > 0
    recovered = bool(spec.get("fault") and injected == 1 and selected and not missing and data_ok)
    if injected != 0 and not spec.get("fault"):
        raise ValueError("Unexpected fixture fault.")
    factual_error = business and (bool(unsupported) or bool(missing) or not data_ok)
    functional = (selection_ok and arg_ok and not missing and data_ok and not unsupported and not unrelated_io and
                  turn.status not in FAILED_TURN and (not bad_calls or recovered))
    return {
        "id": spec["id"], "scenario": scenario, "suite": kind, "prompt": spec["prompt"],
        "status": turn.status, "text": turn.text, "blocks": views, "business": business,
        "success": bool(functional and relevance and concise), "functional_accuracy": bool(functional),
        "business_error": factual_error, "relevance": relevance, "conciseness": concise, "visible_chars": len(text),
        "projection_error": contract, "view_ok": view_ok, "missing_answer_checks": missing,
        "forbidden_answer_checks_matched": defects, "tool_selection": selection_ok, "argument_accuracy": arg_ok,
        "deterministic_data_match": data_ok, "unexpected_tool_names": foreign_calls, "unsupported_facts": unsupported,
        "tool_failures": len(bad_calls), "tool_calls": len(turn.calls), "injected": injected, "recovered": recovered,
        "tool_trace": [safe_json(c) for c in turn.calls], "model_text_trace": debug_trace,
        "blocked_external_attempts": external, "feishu_reads": turn.tool_io.feishu_reads,
        "llm_requests": turn.llm_requests, "elapsed_ms": turn.elapsed_ms, "provider_failure": turn.llm_http_status is not None,
        "llm_http_status": turn.llm_http_status, "llm_error_code": turn.llm_error_code,
        "llm_request_id": turn.llm_request_id,
        "tokens": turn.usage.total_tokens if turn.usage else 0,
        "prompt_tokens": turn.usage.prompt_tokens if turn.usage else 0,
        "completion_tokens": turn.usage.completion_tokens if turn.usage else 0,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True, type=Path)
    parser.add_argument("--version", required=True)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--suite", choices=("paired", "dev", "holdout"), default="paired")
    parser.add_argument("--jobs", type=int, choices=range(1, 9), default=4)
    parser.add_argument("--prepare-only", action="store_true", help="Validate synthetic files and rubric without provider I/O")
    parser.add_argument("--live", action="store_true", help="Explicitly allow Qwen API I/O using only the frozen synthetic corpus")
    parser.add_argument("--case", nargs="+", help="Debug only: run only specified cases and their conversational prerequisites")
    options = parser.parse_args()
    if not (options.prepare_only or options.live) or options.prepare_only and options.live:
        parser.error("Choose exactly one of --prepare-only or --live.")
    project = options.project.resolve()
    sys.path.insert(0, str(project))
    from agent_loop import LogisticsAgent
    from backend_payloads import project_blocks
    from llm_config import load_model_registry
    from llm_client import OpenAICompatibleClient, verify_model
    from safecube_client import SafecubeClient, SafecubeError
    from source_catalog import SourceCatalog
    from source_workspace import DynamicWorkspace

    baseline = "autonomous" not in inspect.signature(LogisticsAgent).parameters
    if not baseline:
        agent_opts = {"autonomous": True}
    else:
        agent_opts = {}
    suite = load_corpus(options.suite)
    selected = set(options.case or ())
    turns = [turn for _, scenario in suite for turn in scenario["turns"]]
    assert len(set(t["id"] for t in turns)) == len(turns)
    if selected and not selected <= {t["id"] for t in turns}:
        parser.error("An evaluation case id does not exist in the selected suite.")
    for turn in turns:
        for pattern in (*turn["facts"], *turn.get("forbid", ())):
            re.compile(pattern)
    with TemporaryDirectory(prefix="oceanpilot-paired-eval-") as cache:
        catalog = SourceCatalog(cache, feishu_enabled=False)
        fixtures = {s["id"]: init_profile(catalog, s["fixture"]) for _, s in suite}
        if options.prepare_only:
            print(dumps({"fixtures": len(fixtures), "turns": len(turns), "native_mode": "baseline" if baseline else "autonomous"}))
            return
        registry = load_model_registry()
        chosen = registry.default_id
        # This local evaluation is intentionally pinned to an operator-configured Qwen host and model,
        # without accepting a caller-supplied provider URL or changing the deployment.
        profile = registry.candidate(chosen)
        host = urlsplit(profile.base_url)
        if host.scheme != "https" or host.hostname not in {"dashscope.aliyuncs.com", "dashscope-intl.aliyuncs.com",
                                                            "dashscope-us.aliyuncs.com"} or profile.model != "qwen3.8-flash":
            parser.error("Evaluation requires the configured qwen3.8-flash DashScope profile.")
        verify_model(registry, chosen)
        registry.mark_verified(chosen)
        abort = Event()

        def blocked(*_, **__):
            raise SafecubeError("configuration", "Safecube disabled for synthetic paired evaluation")

        def run(entry):
            kind, scenario = entry
            scenario_id, cases = scenario["id"], scenario["turns"]
            if selected:
                steps = [i for i, case in enumerate(cases) if case["id"] in selected]
                if not steps:
                    return []
                cases = cases[:1 + max(steps)]
            profile = fixtures[scenario_id]
            state = {}
            workspace = agent = None

            class TraceClient(OpenAICompatibleClient):
                def complete(self, messages, tools, *, timeout):
                    reply = super().complete(messages, tools, timeout=timeout)
                    state["trace"].append({"text": reply.text, "tool_names": [call.name for call in reply.calls],
                                           "finish_reason": reply.finish_reason})
                    return reply

            def init_agent():
                nonlocal workspace, agent
                workspace = DynamicWorkspace(profile, profile.generation)

                def tool_session():
                    session = workspace.tool_session()
                    original = session.execute_query
                    def execute(name, args):
                        if (state["inject"] and state["count"] == 0 and
                                name in ("aggregate_records", "query_records")):
                            state["count"] += 1
                            return {"data_status": "tool_timeout", "reason": FAULT,
                                    "message": "Temporary read timeout for this operation; retry is possible."}
                        return original(name, args)
                    session.execute_query = execute
                    return session

                agent = LogisticsAgent(registry, client_factory=TraceClient, tool_factory=tool_session,
                                       workspace_aware=True, dynamic_queries=True, capture_evidence=True, **agent_opts)
            def close():
                if agent is not None:
                    agent.close()
                if workspace is not None:
                    workspace.close()

            rows = []
            init_agent()
            try:
                for spec in cases:
                    if abort.is_set():
                        rows.append({"id": spec["id"], "scenario": scenario_id, "suite": kind,
                                     "status": "stopped_after_http_403", "skipped": True,
                                     "elapsed_ms": 0, "visible_chars": 0})
                        continue
                    if spec.get("replace"):
                        # The HTTP adapter invalidates old sessions on a source-generation change.
                        close()
                        replace_fixture(profile)
                        init_agent()
                    state.update(inject=spec.get("fault", False), count=0, trace=[])
                    turn = agent.ask(spec["prompt"])
                    if turn.llm_http_status == 403:
                        abort.set()
                    try:
                        blocks, contract = project_blocks(turn), None
                    except Exception as exc:
                        blocks, contract = (), type(exc).__name__
                    result = score(spec, turn, blocks, injected=state["count"], scenario=scenario_id,
                                   kind=kind, contract=contract, debug_trace=state["trace"])
                    if not selected or spec["id"] in selected:
                        rows.append(result)
            finally:
                close()
            return rows

        with patch.object(SafecubeClient, "get_shipment", blocked), ThreadPoolExecutor(max_workers=options.jobs) as pool:
            rows = [row for series in pool.map(run, suite) for row in series]

    options.output.parent.mkdir(parents=True, exist_ok=True)
    summary = {kind: summarize(subset) for kind in ("all", "dev", "holdout")
               if (subset := [row for row in rows if kind in ("all", row["suite"])])}
    result = {"label": options.version, "model": chosen, "data": "synthetic CSV/XLSX only; production Qwen API; no Feishu/Safecube traffic",
              "manifest_sha256": {k: sha256((ROOT / f"overhaul_{k}.json").read_bytes()).hexdigest()
                                  for k in ("dev", "holdout")},
              "script_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
              "utc": datetime.now(timezone.utc).isoformat(), "jobs": options.jobs, "summary": summary, "results": rows}
    options.output.write_text(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True), "utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if abort.is_set():
        raise SystemExit(3)


if __name__ == "__main__":
    main()
