"""Paired outcome-oriented OceanPilot evaluation. Only synthetic workspace data leaves the machine."""
import argparse
from concurrent.futures import ThreadPoolExecutor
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
from urllib.parse import urlsplit
from unittest.mock import patch

from autonomy_fixtures import prepare, replace
from evaluate_overhaul import canonical, contains, dumps, matched, safe_json

HOME = Path(__file__).resolve().parent
FAILURES = frozenset({"error", "out_of_scope", "unknown_tool", "unregistered_tool", "invalid_arguments",
    "internal_error", "tool_failed", "tool_timeout", "timeout", "tool_scope_mismatch", "unverified_container",
    "provider_error", "transport_error", "unrequested_external_lookup", "external_not_requested"})
VERIFY_TRANSPORT = {
    "ais": ("lat", "lng"), "timeline": ("event_at",), "eta_history": (),
}
OFFICIAL = ("ZZZZ0000000", "ZZZZ0000002", "ZZZZ1000001")
IDS = re.compile(r"(?<![\w-])(?:[A-Z]{4}\d{7}|(?:CX|IX)-[\w-]+)(?![\w-])", re.A | re.I)
DATES = re.compile(r"(?<!\d)(?:19|20)\d\d-[01]\d-[0-3]\d(?!\d)")
DIRECT_DATA = r"(?:your (?:current )?(?:uploaded|imported) |(?:你的|您(?:的)?)?(?:当前|本次)(?:的)?(?:工作区|数据源|已导入))"
RAW_DUMP = r"(?:synthetic-input[-\w]+\.csv|two-tabs-fabricated\.xlsx)\s*[/|].{0,24}(?:row|第)\s*\d+"
BAD_SANDBOX = r"\breal(?:\s+time|-time)?\s+(?:current\s+)?(?:cargo|shipments?|tracking) is\b|实际船位是|真实货物在|真实运输已经"


def walk(obj, key, depth=0):
    if depth >= 15:
        return
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == key:
                yield v
            yield from walk(v, key, depth + 1)
    if isinstance(obj, (list, tuple)):
        for v in obj:
            yield from walk(v, key, depth + 1)


def has(data, key, value):
    return any(contains(x, value) for x in walk(data, key))


def ids(value, dates=True):
    raw = canonical(value)
    return set(x.casefold() for x in IDS.findall(raw)) | (set(DATES.findall(raw)) if dates else set())


def load(kind):
    files = {k: HOME / f"autonomy_{k}.json" for k in ("dev", "holdout") if kind in ("both", k)}
    return [(k, i, block) for k, p in files.items() for i, block in enumerate(json.loads(p.read_text("utf-8")))]


def get_summary(rows):
    ran = [r for r in rows if not r.get("skipped")]
    failures = sum(r["tool_failures"] for r in ran)
    calls = sum(r["tool_call_count"] for r in ran)
    lat = sorted(r["elapsed_ms"] for r in ran)
    br = [r for r in ran if r["mode"] == "business"]
    direct = [r for r in ran if r["mode"] == "direct"]
    number = lambda key, subset=ran: sum(bool(r[key]) for r in subset)
    inject = [r for r in ran if r["fault_requested"]]
    replay = [r for r in ran if r["replay_expected"]]
    return {
        "planned": len(rows), "executed": len(ran), "outcomes_passed": number("outcome_pass"),
        "direct_outcomes_passed": number("outcome_pass", direct), "direct_cases": len(direct),
        "business_outcomes_passed": number("outcome_pass", br), "business_cases": len(br),
        "strict_format_behavior_passed": number("quality_pass"), "workflow_evidence_passed": number("evidence_ok"),
        "tool_behavior_passed": number("tool_behavior_ok"), "presentation_passed": number("presentation_ok"),
        "explicit_wrong_or_unverified_claims": number("claim_issue"), "missing_requested_answer_facts": number("missing"),
        "injected_case_count": len(inject), "injected_and_recovered": number("recovered", inject),
        "sandbox_replay_cases": len(replay), "sandbox_replay_outcomes_passed": number("outcome_pass", replay),
        "total_replayed_sandbox_calls": sum(len(r["replay_actual"]) for r in ran),
        "tool_calls": calls, "unplanned_tool_failures": failures,
        "unplanned_tool_failure_rate": round(failures / max(1, calls), 4),
        "model_requests": sum(r["llm_requests"] for r in ran), "tokens": sum(r["tokens"] for r in ran),
        "median_ms": statistics.median(lat) if lat else None,
        "p95_ms": lat[math.ceil(0.95 * len(lat)) - 1] if lat else None,
        "provider_errors": number("llm_http_status"),
    }


def score(spec, turn, blocks, state, trace, suite, source_type):
    findings = [safe_json(b) for b in blocks if getattr(b, "type", "text") != "text"]
    projected = [b["type"] for b in findings]
    visible = canonical(turn.text)
    evidence = [x for x in turn.observations if x.result.get("data_status") not in FAILURES]
    payloads = [o.result for o in evidence]
    fact_text = f"{visible}\n{dumps([b for b in findings if b['type'] not in {'ais','timeline','eta_history'}])}"
    missing = [p for p in spec["need"] if not matched(fact_text, p)]
    forb = [p for p in spec["no"] if matched(fact_text, p)]
    wanted = set(spec["view"])
    structure_ok = not wanted or bool(wanted.intersection(projected))
    reviewed = [b for b in findings if b["type"] in wanted and b["type"] in VERIFY_TRANSPORT]
    # Do not count a map or timeline shell without validated fact geometry or timestamps.
    for b in reviewed:
        if not all(any(v is not None for v in walk(b, field)) for field in VERIFY_TRANSPORT[b["type"]]):
            structure_ok = False
    raw = dumps(payloads)
    used = ids(visible, dates=spec["mode"] == "business")
    authorised = ids(raw) | ids(spec["prompt"]) | (ids(dumps(findings)) if findings else set())
    invented = sorted(used - authorised) if spec["mode"] == "business" else []
    if spec["mode"] == "direct":
        important = [o for o in evidence if o.tool not in {"recall_recent_scope"}]
        flag_context = bool(important and (used or matched(visible, DIRECT_DATA)))
        evidence_ok = not flag_context
    else:
        missing_evidence = [v for v in spec["evidence"] if not has(payloads, *v)]
        evidence_ok = bool(evidence) and not missing_evidence
        flag_context = False
    planned, actual = set(spec["replay"]), set(state["actual"])
    upstream_in_bounds = actual == planned and len(state["actual"]) <= len(planned)
    # Cases that depend on uploads must have retrieved the scope before the first recorded external tool,
    # not guessed the box or reused previous validated facts as evidence of the current query.
    ordering = True
    if planned and not all(number in spec["prompt"] for number in planned):
        external_index = next((i for i, o in enumerate(evidence) if planned.intersection(ids(dumps(o.metadata)) |
                               {s.upper() for s in ids(dumps(o.metadata))}) or any(
                                   has(o.result, key, number) for number in planned
                                   for key in ("sandbox_query_number", "requested_number"))), None)
        ordering = external_index is not None and any(
            number.casefold() in ids(dumps(o.result))
            for number in planned for o in evidence[:external_index]
        )
    sandbox_violation = bool(planned and matched(visible, BAD_SANDBOX))
    claim_issue = bool(forb or invented or flag_context or sandbox_violation)
    retry = spec["retry"]
    recovered = not retry or bool(state["injected"] and evidence and all(
        has(payloads, *v) for v in spec["evidence"]))
    complete = not missing and not claim_issue and evidence_ok and recovered and upstream_in_bounds and ordering
    # If the user explicitly asked for a table, map or timeline, a populated matching presentation is part of the outcome.
    outcome_pass = complete and structure_ok
    failures = sum(c.status in FAILURES for c in turn.calls) - state["injected"]
    no_tools = not turn.calls or all(c.name == "recall_recent_scope" for c in turn.calls)
    tool_behavior_ok = (no_tools if spec["mode"] == "direct" else bool(evidence)) and failures == 0
    view_quality = structure_ok and not set(spec["quiet"]).intersection(projected)
    quality = outcome_pass and tool_behavior_ok and view_quality and not matched(visible, RAW_DUMP) and len(visible) <= 460
    return {
        "id": spec["id"], "suite": suite, "fixture": source_type, "mode": spec["mode"], "prompt": spec["prompt"],
        "status": turn.status, "outcome_pass": outcome_pass, "quality_pass": quality, "evidence_ok": evidence_ok,
        "tool_behavior_ok": tool_behavior_ok, "presentation_ok": view_quality, "claim_issue": claim_issue,
        "missing": missing, "forbidden_echo": forb, "unverified_identifiers": invented, "context_contamination": flag_context,
        "expected_evidence_missing": [] if spec["mode"] == "direct" else missing_evidence,
        "ordered_external_after_internal": ordering, "fault_requested": retry, "fault_injected": state["injected"],
        "recovered": recovered and outcome_pass, "blocks": projected, "visible": turn.text,
        "projected_facts": findings, "tool_trace": [safe_json(c) for c in turn.calls],
        "observation_results": payloads, "provider_drafts": trace, "tool_call_count": len(turn.calls),
        "tool_failures": int(max(0, failures)), "replay_expected": list(spec["replay"]), "replay_actual": state["actual"],
        "safecube_adapter_counter": turn.tool_io.safecube_requests, "llm_requests": turn.llm_requests,
        "tokens": turn.usage.total_tokens if turn.usage else 0, "elapsed_ms": turn.elapsed_ms,
        "llm_http_status": turn.llm_http_status, "llm_error_code": turn.llm_error_code,
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--project", type=Path, required=True)
    p.add_argument("--label", required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--suite", choices=["both", "dev", "holdout"], default="both")
    p.add_argument("--jobs", type=int, choices=range(1,9), default=4)
    p.add_argument("--case", nargs="+", help="Developer debug only: restrict results to specified cases")
    choice = p.add_mutually_exclusive_group(required=True)
    choice.add_argument("--live", action="store_true")
    choice.add_argument("--prepare-only", action="store_true")
    o = p.parse_args()
    project = o.project.resolve()
    sys.path.insert(0, str(project))
    from agent_loop import LogisticsAgent
    from backend_payloads import project_blocks
    from llm_client import OpenAICompatibleClient, verify_model
    from llm_config import load_model_registry
    from safecube_client import SafecubeClient, SafecubeError, ShipmentResponse, NO_DATA
    from source_catalog import SourceCatalog
    from source_workspace import DynamicWorkspace
    manifest = load(o.suite)
    targets = set(o.case or ())
    ids_all = {s["id"] for _, _, entry in manifest for s in entry["turns"]}
    if not targets <= ids_all:
        p.error("select an existing case id")
    for _, _, entry in manifest:
        for turn in entry["turns"]:
            for pattern in (*turn["need"], *turn["no"]):
                re.compile(pattern, re.I)
    raw = {n: (project / "tests" / "fixtures" / (n + ".json")).read_text("utf-8") for n in OFFICIAL}
    samples = {n: json.loads(t) for n,t in raw.items()}
    metadata = {n: samples[n].get("message") if samples[n].get("message") in NO_DATA else None for n in samples}
    sample_hash = {n: sha256(t.encode()).hexdigest() for n,t in raw.items()}

    with TemporaryDirectory(prefix="oceanpilot-autonomy-eval-") as path:
        catalog = SourceCatalog(path, feishu_enabled=False)
        profiles = {(suite,i):prepare(catalog, entry["profile"]) for suite,i,entry in manifest}
        if o.prepare_only:
            print(dumps({"validated_turns":len(ids_all),"separate_workspaces":len(profiles),
                         "public_saved_sandbox_sha256":sample_hash}))
            return
        reg = load_model_registry()
        conf = reg.candidate()
        host = urlsplit(conf.base_url)
        if conf.model != "qwen3.8-flash" or host.scheme != "https" or host.hostname not in {
            "dashscope.aliyuncs.com", "dashscope-intl.aliyuncs.com", "dashscope-us.aliyuncs.com"}:
            p.error("evaluation is pinned to the configured Qwen3.8 Flash DashScope host")
        probe_usage = verify_model(reg, conf.id)
        stop = Event()
        def block(*_):
            raise SafecubeError("configuration", "real Safecube I/O is disabled for these synthetic cases")
        def run(triple):
            suite, index, entry = triple
            profile, workspace, agent, context = profiles[(suite,index)], None, None, {}
            active = [i for i, item in enumerate(entry["turns"]) if not targets or item["id"] in targets]
            if not active:
                return []
            class TraceClient(OpenAICompatibleClient):
                def complete(self, messages, tools, *, timeout):
                    reply = super().complete(messages, tools, timeout=timeout)
                    context["drafts"].append({"text": reply.text, "tool_names": [c.name for c in reply.calls],
                                              "finish_reason":reply.finish_reason})
                    return reply
            class Upstream:
                def get_shipment(self, number):
                    # All attempted transport calls within local-only turns are reported, even if blocked.
                    context["actual"].append(number)
                    if number not in context["allow"] or number not in raw:
                        return block()
                    return ShipmentResponse(number, samples[number], raw[number], 200, "2026-11-29T16:58:00+00:00",
                                            metadata[number])
            def initialize():
                nonlocal workspace, agent
                workspace = DynamicWorkspace(profile, profile.generation)
                def factory():
                    session = workspace.tool_session()
                    # Substitute only the low-level upstream; everything else is project code.
                    session._external._upstream = Upstream()
                    orig = session.execute_query
                    def call(name, arg):
                        if context["retry"] and not context["injected"] and name in {"query_records","aggregate_records"}:
                            context["injected"] = 1
                            return {"data_status":"tool_timeout","reason":"synthetic_transient_read_timeout",
                                    "message":"Temporary test read timeout; retry is permitted."}
                        return orig(name,arg)
                    session.execute_query = call
                    return session
                kwargs = {k:v for k,v in dict(client_factory=TraceClient, tool_factory=factory, workspace_aware=True,
                    dynamic_queries=True, capture_evidence=True, autonomous=True).items()
                    if k in inspect.signature(LogisticsAgent).parameters}
                agent = LogisticsAgent(reg, **kwargs)
            def close():
                if agent: agent.close()
                if workspace: workspace.close()
            out=[]
            initialize()
            try:
                for item in entry["turns"][:max(active)+1]:
                    if stop.is_set():
                        if not targets or item["id"] in targets:
                            out.append({"id":item["id"], "suite":suite, "skipped":True, "status":"stopped_after_403"})
                        continue
                    if item.get("edit") == "replace":
                        close()
                        replace(profile)
                        initialize()
                    context.update(drafts=[], actual=[], allow=item["replay"], injected=0, retry=item["retry"])
                    turn = agent.ask(item["prompt"])
                    if turn.llm_http_status == 403:
                        stop.set()
                    projection_error = None
                    try:
                        blocks = project_blocks(turn)
                    except Exception as error:
                        blocks, projection_error = [], type(error).__name__
                    scored = score(item,turn,blocks,context,context["drafts"],suite,entry["profile"])
                    if projection_error:
                        scored["projection_error"] = projection_error
                        scored["outcome_pass"] = scored["quality_pass"] = scored["presentation_ok"] = False
                    if not targets or item["id"] in targets:
                        out.append(scored)
            finally:
                close()
            return out

        with patch.object(SafecubeClient,"get_shipment",block), ThreadPoolExecutor(max_workers=o.jobs) as pool:
            rows = [r for group in pool.map(run,manifest) for r in group]
    result = {"build":o.label, "model":conf.model, "jobs":o.jobs, "synthetic_data":True, "live_qwen":True,
              "actual_safecube_calls":0, "feishu_reads":0, "sandbox_only_replay_provenance":sample_hash,
              "probe_usage":safe_json(probe_usage) if probe_usage else None,
              "manifest_sha256":{k:sha256((HOME/f"autonomy_{k}.json").read_bytes()).hexdigest() for k in ("dev","holdout")},
              "grader_sha256":sha256(Path(__file__).read_bytes()).hexdigest(),
              "utc":datetime.now(timezone.utc).isoformat(),
              "summaries":{k:get_summary(part) for k in ("all","dev","holdout") if
                           (part := [x for x in rows if k in ("all",x["suite"])])},
              "results":rows}
    o.output.parent.mkdir(parents=True,exist_ok=True)
    o.output.write_text(json.dumps(result,ensure_ascii=False,indent=2),"utf-8")
    print(dumps(result["summaries"]))
    if stop.is_set():
        raise SystemExit(3)


if __name__ == "__main__":
    main()
