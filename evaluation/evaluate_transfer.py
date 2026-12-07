"""Fresh transfer set: live model, generated uploads, no upstream carrier I/O; never read customer files."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import json
import random
import re
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch


def run():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--seed", default=71962, type=int)
    parser.add_argument("--live", action="store_true", required=True)
    args = parser.parse_args()
    sys.path.insert(0, str(args.project.resolve()))
    from agent_loop import LogisticsAgent
    from llm_config import load_model_registry
    from source_catalog import SourceCatalog
    from source_workspace import DynamicWorkspace
    from safecube_client import SafecubeClient
    from llm_client import verify_model
    reg = load_model_registry()
    profile = reg.candidate()
    if profile.model != "qwen3.8-flash" or profile.base_url.rstrip("/") != "https://dashscope.aliyuncs.com/compatible-mode/v1":
        parser.error("expected local Beijing Qwen evaluation configuration")
    verify_model(reg, profile.id)
    rand = random.Random(args.seed)
    name = "Quartz Wharf"
    other = "Rowan Quay"
    code = f"0{rand.randint(1000,9999)}"
    other_code = f"0{rand.randint(1000,9999)}"
    qty = rand.randint(12, 37)
    first, second = qty // 2, qty - qty // 2
    a, b = "ZZZZ0000000", "ZZZZ1000001"
    ledger = (f"Destination Store,Invoice No.,SKU,Product Name,Quantity,Unit,Container No.\n"
              f"{name},BILL-Q7,{code},Pad rings,{first},PCS,{a}\n"
              f"{name},BILL-Q8,{code},Pad rings,{second},PCS,{a}\n"
              f"{other},BILL-R6,{other_code},Shims,6,SET,{b}\n")
    tracker = f"Container No.,Destination Store,Vessel Name,ETA\n{a},{name},Chart Vessel,2031-02-12\n{b},{other},Rowan Star,2031-05-22\n"
    # Assertions derive from fixture contents and explicit user requests, not a reference answer.
    cases = [
        ("sku", [("ledger", ledger)], [
            (f"How many PCS of {code} does {name} have across its invoices? Give the total.", [rf"\b{qty}\b"], [other_code]),
            ("哪些发票构成刚才的合计？只列号码。", ["BILL-Q7", "BILL-Q8"], ["BILL-R6"]),
        ]),
        ("tracker", [("tracker", tracker)], [
            (f"What vessel does the upload name for {other}? Use the file only.", ["Rowan Star"], ["Chart Vessel"]),
            ("这个柜子的台账 ETA 呢？", ["2031[-/年]0?5[-/月]22"], ["2031-02-12"]),
        ]),
        ("both", [("ledger", ledger), ("tracker", tracker)], [
            (f"Which box is associated with invoice BILL-Q8? Just the number.", [a], [b]),
            ("从两份表一起看，整个工作区涉及几个不同的柜号？不要重复计算。", [r"(?<!\d)2(?!\d)|两个|两只|两条"], []),
        ]),
        ("empty", [], [
            ("Before I upload any files, do you know which vessels our company booked? Don't guess.", [r"no\b|not\b|cannot|can't|don't|unable|upload"], [a, "Rowan Star"]),
            ("In general shipping terminology, explain ETD in one sentence.", [r"departure"], [a]),
        ]),
    ]

    def scenario(pair):
        label, uploads, prompts = pair
        with TemporaryDirectory() as tmp:
            catalog = SourceCatalog(tmp, feishu_enabled=False)
            _, source, _ = catalog.get(None)
            for purpose, content in uploads:
                draft = source.upload(purpose + ".csv", content.encode())
                source.connect(draft["draft_id"], draft["sheets"][0]["id"], purpose, None)
            ws = DynamicWorkspace(source, source.generation)
            agent = LogisticsAgent(reg, tool_factory=ws.tool_session, dynamic_queries=True,
                                   workspace_aware=True, capture_evidence=True, autonomous=True)
            results = []
            try:
                for question, must, excluded in prompts:
                    turn = agent.ask(question)
                    if turn.llm_http_status == 403:
                        raise RuntimeError("403: stopping")
                    text = turn.text
                    results.append(dict(scenario=label, question=question, answer=text, status=turn.status,
                        passed=(turn.status in ("ok", "partial") and all(re.search(p, text, re.I) for p in must)
                                and not any(re.search(p, text, re.I) for p in excluded)
                                and not any(c.name in {"track_container","get_eta","track_associated_vessel",
                                          "check_schedule_changes"} for c in turn.calls)),
                        tools=[(c.name,c.status) for c in turn.calls], model_requests=turn.llm_requests,
                        tokens=turn.usage.total_tokens if turn.usage else 0))
            finally:
                agent.close()
                ws.close()
            return results

    with patch.object(SafecubeClient, "get_shipment", side_effect=AssertionError("No carrier requests allowed")), ThreadPoolExecutor(2) as pool:
        rows = [r for group in pool.map(scenario, cases) for r in group]
    args.output.write_text(json.dumps({"seed": args.seed, "rows": rows}, indent=2, ensure_ascii=False), "utf-8")
    print(f'{sum(r["passed"] for r in rows)}/{len(rows)}')

if __name__ == "__main__":
    run()
