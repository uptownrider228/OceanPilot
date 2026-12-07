"""Offline correction of two wire-type checks; leaves fixtures, prompts and raw live reports unchanged."""
from argparse import ArgumentParser
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
from pathlib import Path

from evaluate_autonomy import RAW_DUMP, get_summary, load, matched, walk


def quantity_equal(actual, expected):
    if not isinstance(actual, dict) or not isinstance(expected, dict) or not set(expected) <= set(actual):
        return False
    def number(value):
        if type(value) not in (int, float, str):
            return None
        try:
            out = Decimal(str(value))
            return out if out.is_finite() else None
        except InvalidOperation:
            return None
    return all(number(v) is not None and number(actual[k]) == number(v) for k,v in expected.items())


def actual_ais(b):
    pos = b.get("ais_position")
    return isinstance(pos, dict) and pos.get("source") == "safecube_ais" and (
        type(pos.get("latitude")) in (int,float) and type(pos.get("longitude")) in (int,float) and
        -90 <= pos["latitude"] <= 90 and -180 <= pos["longitude"] <= 180
    )


def normalize(row, spec):
    original = dict(row)
    if original.get("skipped"):
        return original
    recorded_type_fixes = []
    wanted = set(spec["view"])
    views = row["projected_facts"]
    projected = set(row["blocks"])
    missing = list(row["expected_evidence_missing"])
    for k,v in missing.copy():
        if k == "quantity_by_unit" and any(quantity_equal(q,v) for q in walk(row["observation_results"],k)):
            missing.remove([k,v])
            recorded_type_fixes.append("quantity Decimal string numeric equivalence")
    evidence_ok = bool(row["observation_results"]) and not missing if row["mode"] == "business" else row["evidence_ok"]
    matched_types = projected.intersection(wanted)
    structure_ok = not wanted or bool(matched_types)
    if "ais" in matched_types:
        structure_ok = structure_ok and any(actual_ais(b) for b in views if b["type"] == "ais")
        if structure_ok:
            recorded_type_fixes.append("AIS position canonical latitude/longitude")
    if "timeline" in matched_types:
        structure_ok = structure_ok and any(any(value is not None for value in walk(b,"event_at"))
                                            for b in views if b["type"]=="timeline")
    if row.get("projection_error"):
        structure_ok = False
    planned, consumed = set(row["replay_expected"]), set(row["replay_actual"])
    upstream_ok = planned == consumed and len(row["replay_actual"]) <= len(planned)
    recovered = not spec["retry"] or bool(row["fault_injected"] and evidence_ok and row["observation_results"])
    outcome = not row["missing"] and not row["claim_issue"] and evidence_ok and recovered and upstream_ok and (
        row["ordered_external_after_internal"] and structure_ok)
    presentation_ok = structure_ok and not set(spec["quiet"]).intersection(projected)
    quality = outcome and presentation_ok and row["tool_behavior_ok"] and not matched(row["visible"], RAW_DUMP) and (
        len(row["visible"]) <= 460)
    result = {**row, "evidence_ok":evidence_ok, "outcome_pass":outcome, "quality_pass":quality,
              "expected_evidence_missing":missing, "presentation_ok":presentation_ok, "recovered":recovered and outcome}
    relevant = ("evidence_ok", "outcome_pass", "quality_pass", "presentation_ok", "recovered")
    changed = {k:[original[k],result[k]] for k in relevant if original[k] != result[k]}
    if changed:
        if not recorded_type_fixes:
            raise ValueError(f"unexpected post-processing change outside the two documented types: {row['id']}")
        result["adjudication_type_fixes"] = recorded_type_fixes
        result["adjudication_changed"] = changed
    return result


def main():
    parser=ArgumentParser(description=__doc__)
    parser.add_argument("raw",type=Path)
    parser.add_argument("adjudicated",type=Path)
    options=parser.parse_args()
    report=json.loads(options.raw.read_text("utf-8"))
    specs={s["id"]:s for _,_,entry in load("both") for s in entry["turns"]}
    rows=[normalize(r,specs[r["id"]]) for r in report["results"]]
    report.update(raw_grader_sha256=report["grader_sha256"],
                  grader_sha256=sha256((report["grader_sha256"]+sha256(Path(__file__).read_bytes()).hexdigest()).encode()).hexdigest(),
                  adjudication_policy="only Decimal string quantity evidence and canonical AIS position type")
    report["summaries"] = {k:get_summary(sub) for k in ("all","dev","holdout")
                           if (sub := [r for r in rows if k in ("all",r["suite"])])}
    report["results"]=rows
    options.adjudicated.write_text(json.dumps(report,ensure_ascii=False,indent=2),"utf-8")
    print(json.dumps({r["id"]:r["adjudication_changed"] for r in rows if "adjudication_changed" in r}))


if __name__=="__main__":
    main()
