"""Deterministic, read-only views of one active directory snapshot of imported logistics rows."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
import re

from internal_logistics import lookup_key
from safecube_client import SANDBOX_NUMBERS


_HEADER = re.compile(r"[A-Z]{4}[0-9]{7}\Z")
_IDS = ("contract_number", "invoice_number", "contract_or_invoice_number")
_STRONG = ("loading_number", "shipment_id", "invoice_number", "booking_number", "bill_of_lading_number")
_TRANSPORT = ("carrier", "vessel", "voyage_number", "pol", "pod", "eta", "transport_status", "data_updated_at")
ISSUE_LIMIT = 150


def container_number(value):
    """Only explicit container columns may supply a syntactically valid box number."""
    number = lookup_key(value).upper()
    return number if number in SANDBOX_NUMBERS or _HEADER.fullmatch(number) else None


def _unique(values):
    seen = {}
    for value in values:
        if (key := lookup_key(value)):
            seen.setdefault(key, value)
    return list(seen.values())


def _identifiers(row):
    # An explicitly mixed header is not equivalent to a known invoice OR contract field.
    return frozenset((key, value) for key in dict.fromkeys((*_IDS, *_STRONG)) if (value := lookup_key(row.get(key))))


def _same_field(a, b, key):
    left, right = lookup_key(a.get(key)), lookup_key(b.get(key))
    return bool(left and left == right)


def _compatible(a, b):
    # A box can reappear on another voyage; shared business IDs alone don't combine two named voyages.
    for key in dict.fromkeys((*_IDS, *_STRONG, "voyage_number")):
        left, right = lookup_key(a.get(key)), lookup_key(b.get(key))
        if left and right and left != right:
            return False
    return True


def _movement(a):
    return tuple(lookup_key(a.get(k)) for k in ("vessel", "voyage_number", "pol", "pod"))


def _timing_mismatch(left, right):
    if not isinstance(left, str) or not isinstance(right, str) or (len(left) == 10) != (len(right) == 10):
        return False
    try:
        a, b = datetime.fromisoformat(left), datetime.fromisoformat(right)
    except ValueError:
        return False
    return (a.tzinfo is None) == (b.tzinfo is None) and a != b


@dataclass(frozen=True)
class SourceRows:
    kind: str
    file: str
    sheet: str
    rows: list
    source_id: str | None = None
    revision: int | None = None
    purpose: str | None = None
    mapping: dict | None = None
    headers: tuple[str, ...] = ()
    header_row: int | None = None

    def origin(self, row):
        extra = {key: value for key, value in (("source_id", self.source_id), ("revision", self.revision),
                                               ("purpose", self.purpose)) if value is not None}
        return {"file": self.file, "sheet": self.sheet, "row": row.get("source_row"), **extra}


class BusinessSnapshot:
    """Tracker observations and SKU allocations stay separate. No rule changes an imported row."""

    def __init__(self, ledger=None, tracker=None, *, ledgers=(), trackers=(), source_metadata=()):
        self.ledgers = tuple(ledgers) or ((ledger,) if ledger is not None else ())
        self.trackers = tuple(trackers) or ((tracker,) if tracker is not None else ())
        self.sources = self.ledgers + self.trackers
        self.source_metadata = tuple(source_metadata)
        # Old callers only use these entry points as role-presence checks. Query
        # rows below always use every source, never use the first sheet as priority.
        self.ledger = self.ledgers[0] if self.ledgers else None
        self.tracker = self.trackers[0] if self.trackers else None
        self.tracker_rows = [
            {**row, "container_number": container_number(row.get("container_number")),
             "source_ref": source.origin(row)}
            for source in self.trackers for row in source.rows
        ]
        ledger_rows = [(source, row) for source in self.ledgers for row in source.rows]
        by_id, by_box = defaultdict(set), defaultdict(set)
        ledger_boxes, tracker_boxes = defaultdict(set), defaultdict(set)
        for _, row in ledger_rows:
            for key in _identifiers(row):
                if (number := container_number(row.get("ledger_container_number"))):
                    ledger_boxes[key].add(number)
        for index, row in enumerate(self.tracker_rows):
            if (number := row["container_number"]):
                by_box[number].add(index)
            for key in _identifiers(row):
                by_id[key].add(index)
                if number:
                    tracker_boxes[key].add(number)
        self.counts = Counter()
        self.issues = []
        self.items = []
        self._excluded_boxes = set()
        self._issues_total = 0
        self._conflict_issue_count = 0
        # Mark all rows in an exact allocation group with conflicting evidence, not just the first row.
        for source, original in ledger_rows:
            row = {**original, "source_ref": source.origin(original)}
            box = container_number(original.get("ledger_container_number"))
            row["ledger_container_number"] = box
            ids = _identifiers(row)
            match_indices = set().union(*(by_id[k] for k in ids), by_box.get(box, set()))
            candidates = [self.tracker_rows[i] for i in sorted(match_indices)
                          if _compatible(row, self.tracker_rows[i])]
            exact_box = [self.tracker_rows[i] for i in sorted(by_box.get(box, set()))]
            same = [other for other in candidates if box and other["container_number"] == box]
            strong = [other for other in candidates if any(_same_field(row, other, k) for k in _STRONG)]
            conflicting = []
            for other in strong:
                other_box = other["container_number"]
                # An invoice can span several allocations, unlike an explicit loading group.
                if box and other_box and other_box != box and (
                    _same_field(row, other, "loading_number") or not same and
                    self._sole_box_claim(row, other, ledger_boxes, tracker_boxes, _STRONG[1:])
                ):
                    conflicting.append(other)
            if box and not same and not strong:
                conflicting += [other for other in candidates if other["container_number"] not in (None, box)
                                and not row.get("loading_number") and not other.get("loading_number")
                                and self._sole_box_claim(row, other, ledger_boxes, tracker_boxes, _IDS)]
            if conflicting:
                row["container_link_status"] = "conflict"
                others = [other for other in conflicting if other["container_number"]]
                self._excluded_boxes.update([box, *(other["container_number"] for other in others)])
                for other in others:
                    self._issue("conflict", row, other)
            elif exact_box:
                row["container_link_status"] = "verified"
                evidence = self._ordered_evidence(same or exact_box)
                row["container_source_ref"] = evidence[0]
                row["container_evidence_refs"] = evidence
                if same:
                    self._verify_transport(row, same)
            elif not box and strong:
                # Prevent choosing a candidate from a partially identified / split invoice. A
                # matching loading ID may override such broader invoice uncertainty.
                direct = [other for other in strong if _same_field(row, other, "loading_number")]
                qualifying = direct or strong
                proposed = {other["container_number"] for other in qualifying if other["container_number"]}
                stable = len(proposed) == 1 and all(other["container_number"] for other in qualifying)
                if direct:
                    loading_key = "loading_number", lookup_key(row.get("loading_number"))
                    stable = stable and len(ledger_boxes[loading_key] | tracker_boxes[loading_key]) <= 1
                else:
                    invoice_keys = {k for k in ids if k[0] in _STRONG[1:] and any(
                        _same_field(row, other, k[0]) for other in qualifying)}
                    stable = stable and not row.get("loading_number") and all(
                        not other.get("loading_number") for other in qualifying
                    ) and all(len(ledger_boxes[k] | tracker_boxes[k]) <= 1 for k in invoice_keys)
                if stable:
                    evidence = self._ordered_evidence(qualifying)
                    picked = next(item for item in qualifying if item["source_ref"] == evidence[0])
                    row.update(ledger_container_number=picked["container_number"], container_link_status="filled",
                               container_source_ref=evidence[0], container_evidence_refs=evidence)
                    self._issue("filled", row, picked)
                else:
                    row["container_link_status"] = "ambiguous"
                    self._report_ambiguous(row, qualifying)
            elif not box and any(other["container_number"] for other in candidates):
                row["container_link_status"] = "ambiguous"
                self._report_ambiguous(row, candidates)
            elif box:
                row["container_link_status"] = "ledger_only"
            else:
                row["container_link_status"] = "missing"
            self.counts[row["container_link_status"]] += 1
            self.items.append(row)

        self.has_products = any(r.get("product_name") or r.get("sku") for r in self.items)
        self.has_sku = any(r.get("sku") for r in self.items)
        self._inventory = None

    @staticmethod
    def _origin_key(ref):
        return (ref.get("source_id") or "", ref.get("file") or "", ref.get("sheet") or "", ref.get("row") or 0)

    @classmethod
    def _ordered_evidence(cls, rows):
        refs = {cls._origin_key(item["source_ref"]): item["source_ref"] for item in rows}
        return [refs[key] for key in sorted(refs)[:8]]

    @staticmethod
    def _sole_box_claim(row, other, left, right, fields):
        for field in fields:
            if _same_field(row, other, field):
                key = field, lookup_key(row[field])
                if len(left[key]) == len(right[key]) == 1:
                    return True
        return False

    def _report_ambiguous(self, row, candidates):
        matches = [other for other in candidates if other["container_number"]]
        if not matches:
            self._issue("ambiguous", row)
        else:
            seen = set()
            for other in matches:
                if other["container_number"] not in seen:
                    self._issue("ambiguous", row, other)
                    seen.add(other["container_number"])

    def _issue(self, status, row, tracker=None):
        self._report({
            "status": status, "field": "container_number",
            "contract_number": row.get("contract_number"),
            "loading_number": row.get("loading_number"),
            "ledger_value": row.get("source_container_input") or (
                None if status == "filled" else row.get("ledger_container_number")) or row.get("container_number_raw"),
            "tracker_value": ((tracker.get("source_container_input") or tracker.get("container_number") or
                               tracker.get("container_number_raw")) if tracker else None),
            "ledger": row["source_ref"], "tracker": tracker.get("source_ref") if tracker else None,
        })

    def _report(self, issue):
        self._issues_total += 1
        high = issue["status"] in {"conflict", "field_mismatch"}
        # Retain the most important evidence without using the display list to decide associations.
        if len(self.issues) < ISSUE_LIMIT:
            self.issues.append(issue)
            self._conflict_issue_count += int(high)
        elif high and self._conflict_issue_count < ISSUE_LIMIT:
            for i in range(len(self.issues) - 1, -1, -1):
                if self.issues[i]["status"] not in {"conflict", "field_mismatch"}:
                    self.issues[i] = issue
                    self._conflict_issue_count += 1
                    break

    def _verify_transport(self, row, candidates):
        for other in candidates:
            same_voyage = _same_field(row, other, "voyage_number")
            if not same_voyage and not _same_field(row, other, "loading_number"):
                continue
            comparisons = [(field, row.get(field), other.get(field)) for field in ("carrier", "vessel", "pol", "pod")]
            # ETA fields describe different estimates. Compare only the same
            # type for a verified voyage/port and comparable temporal precision.
            if same_voyage and _same_field(row, other, "pod"):
                for field, left, right in (("eta", "eta", "eta"),
                                           ("eta_original", "ledger_original_eta", "original_eta"),
                                           ("eta_latest", "ledger_latest_eta", "latest_eta")):
                    a, b = row.get(left), other.get(right)
                    if _timing_mismatch(a, b):
                        comparisons.append((field, a, b))
            for field, a, b in comparisons:
                if lookup_key(a) and lookup_key(b) and lookup_key(a) != lookup_key(b):
                    self.counts["field_mismatch"] += 1
                    self._report({"status": "field_mismatch", "field": field, "ledger_value": a,
                                  "tracker_value": b, "ledger": row["source_ref"], "tracker": other["source_ref"]})

    def scope(self, field, value):
        key = lookup_key(value)
        if not key:
            return [], []
        if field == "container_number":
            items = [row for row in self.items if row["ledger_container_number"] == container_number(value)
                     and row["ledger_container_number"] and row["container_link_status"] != "conflict"]
        else:
            items = [row for row in self.items if lookup_key(row.get(field)) == key]
        tracker = [] if field == "sku" else [
            row for row in self.tracker_rows if lookup_key(row.get(field)) == key
        ]
        return items, tracker

    def scope_boxes(self, items, tracker):
        disputed = self._excluded_boxes  # Inventory shows both claims, automatic tracking uses neither.
        okay = [row["ledger_container_number"] for row in items
                if row["container_link_status"] != "conflict" and row["ledger_container_number"] not in disputed]
        return _unique([*okay, *(row["container_number"] for row in tracker if row["container_number"] not in disputed)])

    def scope_issues(self, items):
        origins = {self._origin_key(row["source_ref"]) for row in items}
        rank = {"conflict": 0, "field_mismatch": 1, "ambiguous": 2, "filled": 3}
        return sorted((issue for issue in self.issues if self._origin_key(issue["ledger"]) in origins),
                      key=lambda issue: rank[issue["status"]])

    @property
    def inventory(self):
        if self._inventory is not None:
            return self._inventory
        by_box = defaultdict(lambda: {"items": [], "observations": [], "disputed_claims": []})
        for row in self.items:
            if row["ledger_container_number"]:
                section = "disputed_claims" if row["container_link_status"] == "conflict" else "items"
                by_box[row["ledger_container_number"]][section].append(row)
        for row in self.tracker_rows:
            if row["container_number"]:
                by_box[row["container_number"]]["observations"].append(row)
        inventory = {}
        for number, values in by_box.items():
            observed = values["observations"]
            items = values["items"]
            store_names = _unique(r.get("store") for r in (*items, *observed))
            movements = {_movement(row) for row in (*observed, *items) if lookup_key(row.get("voyage_number"))}
            voyages = {movement[1] for movement in movements}
            related = [r for r in items if r["container_link_status"] != "conflict"]
            transport = {}
            for key in _TRANSPORT:
                # Do not pull attributes across different voyages or choose conflicting field values.
                candidates = _unique((r.get(key) or ((r.get("ledger_latest_eta") or r.get("latest_eta")) if key == "eta" else None))
                                     for r in (*observed, *related))
                transport[key] = candidates[0] if len(candidates) == 1 and len(voyages) <= 1 else None
            inventory[number] = {
                "container_number": number, "store": " / ".join(map(str, store_names)) or None,
                **transport, "records": values, "multiple_movements": len(voyages) > 1,
                "has_conflict": number in self._excluded_boxes,
            }
        self._inventory = inventory
        return inventory

    def validation(self):
        known_raw = {n for n in [
            *(container_number(r.get("ledger_container_number")) for source in self.ledgers for r in source.rows),
            *(r["container_number"] for r in self.tracker_rows),
        ] if n}
        missing = sum(not container_number(r.get("ledger_container_number")) for source in self.ledgers for r in source.rows)
        missing += sum(not r["container_number"] for r in self.tracker_rows)
        return {"counts": dict(self.counts), "known_containers": len(known_raw),
                "missing_container_records": missing, "issues": sorted(self.issues,
                    key=lambda issue: {"conflict": 0, "field_mismatch": 1, "ambiguous": 2, "filled": 3}.get(issue["status"], 4)),
                "total_issues": self._issues_total, "issues_truncated": self._issues_total > ISSUE_LIMIT}

    def views(self):
        """Grouped previews. Totals use every row, with known units kept separate without conversion."""
        ledger_ids = set(map(id, self.items))

        def pack(buckets):
            data = []
            for name, rows in buckets.items():
                units = {}
                sources, missing_quantity, unknown_unit = [], 0, 0
                for row in rows:
                    if len(sources) < 5 and (origin := row.get("source_ref")) and origin not in sources:
                        sources.append(origin)
                    if id(row) not in ledger_ids:
                        continue
                    quantity = row.get("quantity")
                    unit = row.get("quantity_unit")
                    if type(quantity) not in (int, float):
                        missing_quantity += 1
                    elif not lookup_key(unit):
                        unknown_unit += 1
                    else:
                        key = lookup_key(unit)
                        label, total = units.get(key, (unit, Decimal(0)))
                        units[key] = label, total + Decimal(str(quantity))
                data.append({"key": name, "record_count": len(rows),
                             "quantity_by_unit": {str(unit): format(total, "f") for unit, total in units.values()},
                             "quantity_missing_rows": missing_quantity, "quantity_unit_missing_rows": unknown_unit,
                             "source_refs": sources})
            return {"count": len(data), "groups": data[:150], "truncated": len(data) > 150}

        items, tracker = self.items, self.tracker_rows

        def group(field, rows):
            values = defaultdict(list)
            display = {}
            for row in rows:
                if key := lookup_key(row.get(field)):
                    values[display.setdefault(key, str(row[field]))].append(row)
            return values

        vessel = defaultdict(list)
        for row in (*items, *tracker):
            if (ship := row.get("vessel")):
                vessel[(ship, row.get("voyage_number"))].append(row)
        return {
            "by_sku": pack(group("sku", items)),
            "by_contract": pack(group("contract_number", (*items, *tracker))),
            "by_invoice": pack(group("invoice_number", (*items, *tracker))),
            "by_business_reference": pack(group("contract_or_invoice_number", (*items, *tracker))),
            "by_store": pack(group("store", (*items, *tracker))),
            "by_container": pack({number: [*v["records"]["items"], *v["records"]["observations"]]
                                  for number, v in self.inventory.items()}),
            "by_vessel": pack({(" · ".join(filter(None, (ship, voyage)))): rows
                               for (ship, voyage), rows in vessel.items()}),
        }
