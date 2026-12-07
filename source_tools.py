"""Query the current workspace snapshot with capability-scoped local and Sandbox tools."""

from datetime import datetime, timezone

from agent_tools import (
    BOX_LIMIT, ETA_HISTORY_TOOL, INVENTORY_ITEMS_TOOL, INVENTORY_TOOL, SCHEDULE_TOOL,
    SOURCE_STATUS_TOOL, SUMMARY_TOOL, TRACK_INVENTORY_TOOL, TRANSPORT_TOOLS, VESSEL_TOOL,
    WORKSPACE_TOOL_NAMES, LogisticsToolSession,
)
from internal_logistics import LedgerUnavailable, get_ledger_summary, lookup_key
from logistics_tools import get_associated_vessel
from safecube_client import SANDBOX_NUMBERS
from source_business import container_number


_FILTERS = {"query_by_store": "store", "track_store_shipments": "store",
            "query_by_contract": "contract_number", "track_contract_shipments": "contract_number",
            "query_by_sku": "sku", "query_by_container": "container_number"}
_LABELS = {"xlsx": "XLSX upload", "csv": "CSV upload", "demo": "Sandbox demo dataset",
           "feishu": "Feishu Sheets"}
_INVENTORY_PREVIEW = 25
_VESSEL_PREVIEW = 20
_VOYAGE_PREVIEW = 8
_DIRECT_TOOLS = frozenset({"track_container", "get_eta", VESSEL_TOOL, SCHEDULE_TOOL, ETA_HISTORY_TOOL})
_TRANSPORT_FIELDS = (
    "container_number", "store", "carrier", "vessel", "voyage_number", "pol", "pod", "eta",
    "transport_status", "data_updated_at", "multiple_movements", "has_conflict",
)
# Only these canonical semantic fields may appear in the capability context. Source filenames,
# sheet names, human-entered header text, and cell values do not go into its provider prompt.
_CAPABILITY_FIELDS = frozenset({
    *_TRANSPORT_FIELDS, "ledger_container_number", "ledger_original_eta", "ledger_latest_eta",
    "sku", "product_name", "quantity", "quantity_unit", "contract_number", "invoice_number",
    "contract_or_invoice_number", "loading_number", "booking_number", "bill_of_lading_number",
    "shipment_date", "etd", "note",
})


class WorkspaceTools(LogisticsToolSession):
    def __init__(self, reader, *, history, safecube=None, source_metadata=None, sandbox_configured=False,
                 query_inventory=None):
        super().__init__(reader=lambda: ([], "xlsx"), source_reader=True, mapping_loader=lambda: {},
                         history=history, safecube=safecube)
        self._snapshot_reader = reader
        self._snapshot = None
        self._snapshot_error = None
        self._source_metadata = source_metadata
        self._query_inventory = query_inventory
        self._canonical_engine = None
        self._loaded_inventory = None
        self._capability_context = None
        self._sandbox_configured = bool(sandbox_configured or safecube is not None)
        self._ledger_source = "Uploaded spreadsheets"

    def _business(self):
        if self._snapshot_error is not None:
            raise self._snapshot_error
        if self._snapshot is None:
            try:
                self._snapshot = self._snapshot_reader()
            except LedgerUnavailable as error:
                self._snapshot_error = error
                raise
            self._ledger_fetched_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
            present = [src for src in (self._snapshot.ledger, self._snapshot.tracker) if src is not None]
            if present:
                self._ledger_source = (_LABELS[present[0].kind] if len({src.kind for src in present}) == 1
                                       else "Uploaded spreadsheets")
        return self._snapshot

    def _query_snapshot(self):
        if self._canonical_engine is None:
            from data_query import QueryEngine
            catalog = self._query_inventory() if self._query_inventory is not None else {}
            self._loaded_inventory = catalog
            snapshot = catalog.get("snapshot")
            if snapshot is None:
                snapshot = self._business()
            else:
                self._snapshot = snapshot
            self._canonical_engine = QueryEngine(snapshot, sources=catalog.get("sources"),
                                                 monitor_numbers=catalog.get("monitor_numbers", ()),
                                                 generation=catalog.get("generation"))
        return self._canonical_engine

    def query_context(self):
        """Read availability from the same immutable turn snapshot used by every operation."""
        context = self._query_snapshot().inspect_data_sources()
        context["external_transport"] = "safecube_sandbox" if self._sandbox_configured else "not_configured"
        return self.result_for_model("inspect_data_sources", context)

    @staticmethod
    def _lookup_shipment_scope(engine, *, field, value, output="container_numbers"):
        from data_query import PRODUCT_VIEW_FIELDS

        operation = "aggregate_records" if output == "container_numbers" else "query_records"
        filters = [{"field": field, "op": "eq", "value": value}]

        def wrap(data, effective=filters):
            return {**data, "canonical_operation": operation, "evidence_filters": effective}

        if field in {"store", "store_name"}:
            # Resolve a store entity first, across both imported grains. A display
            # row or a first page is not sufficient evidence of a unique match.
            exact = engine.aggregate_records(metric="list_distinct", field="store", filters=filters)
            if exact["data_status"] == "no_matches" and len(lookup_key(value)) >= 2:
                probe_filters = [{"field": "store", "op": "contains", "value": value}]
                probe = engine.aggregate_records(metric="list_distinct", field="store", filters=probe_filters)
                discovery = next(iter(probe.get("text_discovery", ())), {})
                if probe["data_status"] == "ok" and discovery.get("candidate_count") == 1:
                    [entry] = discovery["candidates"]
                    # The confirmed store name also matches tracker rows that
                    # carry only its verified ID, and preserves name-only ledger rows.
                    filters = [{"field": "store", "op": "eq",
                                "value": entry["store_name"] or entry["store_id"]}]
                elif discovery.get("ambiguous") or probe["data_status"] == "ambiguous_relationship":
                    return wrap({"data_status": "ambiguous_relationship", "reason": "multiple_store_matches",
                                 "text_discovery": probe.get("text_discovery", ()),
                                 "records": [], "values": []}, ())
            elif (exact["data_status"] == "ambiguous_relationship" or (exact.get("value_count") or 0) > 1):
                return wrap({"data_status": "ambiguous_relationship", "reason": "multiple_store_matches",
                             "text_discovery": [{"field": "store", "ambiguous": True,
                                                 "candidates": exact.get("values", ()),
                                                 "candidate_count": exact.get("value_count"),
                                                 "truncated": exact.get("truncated", False)}],
                             "records": [], "values": []}, ())
        if output == "container_numbers":
            data = engine.aggregate_records(metric="list_distinct", field="container_number", filters=filters)
        else:
            data = engine.query_records(scope="products", fields=PRODUCT_VIEW_FIELDS, filters=filters, limit=18)
        return wrap(data, filters)

    def execute_query(self, name, args):
        if self._cancelled.is_set():
            return {"data_status": "timeout"}
        from query_protocol import SHIPMENT_SCOPE_TOOL
        engine = self._query_snapshot()
        if name == SHIPMENT_SCOPE_TOOL:
            data = self._lookup_shipment_scope(engine, **args)
        elif name == "inspect_data_sources":
            data = engine.inspect_data_sources(include_names=True)
        elif name == "query_records":
            data = engine.query_records(**args)
        elif name == "aggregate_records":
            data = engine.aggregate_records(**args)
        elif name == "reconcile_records":
            data = engine.reconcile_records(**args)
        else:
            return {"data_status": "invalid_arguments", "reason": "unknown_tool"}
        sources = self._loaded_inventory.get("sources", ()) if self._loaded_inventory else ()
        demo = bool(sources and all(row.get("kind") == "demo" for row in sources))
        return {**data, "business_source": "Sandbox demo dataset" if demo else "Uploaded spreadsheets"}

    @staticmethod
    def result_for_model(name, result):
        """Provenance can be displayed locally without sending raw headers/files upstream."""
        hide = {"file", "name", "sheet", "sheet_name", "field_lineage", "headers", "mapped_headers",
                "source_ref", "container_source_ref", "origins", "ledger", "tracker", "product_view_rows"}
        # 'name' is also a transport/vessel name: remove only canonical source metadata names.
        from query_protocol import LOCAL_QUERY_TOOLS
        if name not in LOCAL_QUERY_TOOLS:
            return result
        def clean(value, depth=0):
            if depth >= 12:
                return None
            if isinstance(value, dict):
                return {k: clean(v, depth + 1) for k, v in value.items() if k not in hide}
            if isinstance(value, (list, tuple)):
                return [clean(v, depth + 1) for v in value[:50]]
            return value[:200] if isinstance(value, str) else value
        return clean(result)

    @staticmethod
    def _fields(rows):
        return sorted({key for row in rows for key, value in row.items() if key in _CAPABILITY_FIELDS
                       and value is not None and value != ""})

    def capabilities(self):
        """Actual state of the current generation; safe to show the model without business row data."""
        if self._capability_context is not None:
            return self._capability_context
        configured, source_error = (), None
        try:
            if self._source_metadata:
                configured = self._source_metadata()
            business = self._business()
        except LedgerUnavailable as error:
            source_error, business = error.status, None
        loaded = {} if business is None else {"ledger": business.ledger, "tracker": business.tracker}
        active = {source["purpose"]: source for source in configured if source["purpose"] in ("ledger", "tracker")}
        sources = []
        for purpose in ("ledger", "tracker"):
            src = loaded.get(purpose)
            rows = src.rows if src is not None else ()
            meta = active.get(purpose, {})
            kind = src.kind if src is not None else meta.get("kind")
            if kind not in _LABELS:
                continue
            sources.append({
                "purpose": purpose, "kind": kind, "status": "available" if src is not None else "unavailable",
                "fields": self._fields(rows),
                "mapped_fields": sorted(set(meta.get("fields", ())) & _CAPABILITY_FIELDS),
                "record_count": len(rows) if src is not None else None,
            })
        fields = set().union(*(source["fields"] for source in sources))
        inventory = business.inventory if business is not None else {}
        readable = sum(source["status"] == "available" for source in sources)
        status = ("available" if readable and readable == len(sources) else "partial" if readable else
                  "source_unavailable" if sources or source_error else "not_connected")
        self._capability_context = {
            "workspace_status": status, "sources": sources,
            "capabilities": {
                "internal_records": bool(any(source["record_count"] for source in sources)),
                "containers": bool(inventory),
                "vessels": "vessel" in fields,
                "items": bool(business is not None and business.has_products),
                "sku": "sku" in fields,
                "contracts": bool({"contract_number", "contract_or_invoice_number"} & fields),
                "stores": "store" in fields,
                "stored_status": "transport_status" in fields,
                "stored_eta": bool({"eta", "ledger_latest_eta", "ledger_original_eta"} & fields),
                "sandbox_tracking": self._sandbox_configured and any(
                    self._sandbox_eligible(number, record) for number, record in inventory.items()
                ),
            },
        }
        return self._capability_context

    def available_tool_names(self):
        """Schemas follow current available data, not whatever sources existed in older turns."""
        caps = self.capabilities()["capabilities"]
        allowed = set(_DIRECT_TOOLS | WORKSPACE_TOOL_NAMES | {SUMMARY_TOOL})
        if caps["stores"]:
            allowed.update(("query_by_store", "track_store_shipments"))
        if caps["contracts"]:
            allowed.update(("query_by_contract", "track_contract_shipments"))
        if caps["sku"]:
            allowed.add("query_by_sku")
        if caps["containers"]:
            allowed.add("query_by_container")
        return frozenset(allowed)

    @staticmethod
    def _sandbox_eligible(number, record):
        return (number in SANDBOX_NUMBERS and not record["has_conflict"] and not record["multiple_movements"])

    def can_track_container(self, number):
        # Direct Sandbox samples remain available without an upload. A known
        # ambiguous or disputed association must be resolved before live lookup.
        record = self._business().inventory.get(number)
        return record is None or not (record["has_conflict"] or record["multiple_movements"])

    @staticmethod
    def _saved_transport(record):
        return {key: record[key] for key in _TRANSPORT_FIELDS if record.get(key) is not None}

    def _inventory(self, business):
        numbers = list(business.inventory)
        vessel_sources = {}
        for row in (*business.items, *business.tracker_rows):
            label = row.get("vessel")
            if not lookup_key(label):
                continue
            _, voyages = vessel_sources.setdefault(lookup_key(label), (label, {}))
            if (key := lookup_key(row.get("voyage_number"))):
                voyages.setdefault(key, row["voyage_number"])
        vessels = [{"name": str(label)[:180], "voyage_numbers": [str(v)[:120] for v in list(voyages.values())[:_VOYAGE_PREVIEW]],
                    "voyages_truncated": len(voyages) > _VOYAGE_PREVIEW}
                   for label, voyages in list(vessel_sources.values())[:_VESSEL_PREVIEW]]
        return {
            "source": self._ledger_source, "data_status": "ok",
            "workspace_status": self.capabilities()["workspace_status"],
            "unique_container_count": len(numbers), "unique_containers": len(numbers),
            "containers": numbers[:_INVENTORY_PREVIEW], "containers_truncated": len(numbers) > _INVENTORY_PREVIEW,
            "vessel_count": len(vessel_sources), "vessels": vessels, "vessels_truncated": len(vessel_sources) > _VESSEL_PREVIEW,
            "conflicting_container_count": sum(row["has_conflict"] for row in business.inventory.values()),
            "multiple_voyage_container_count": sum(row["multiple_movements"] for row in business.inventory.values()),
            "items_source_available": business.has_products,
            "saved_transport": [self._saved_transport(business.inventory[number]) for number in numbers[:BOX_LIMIT]],
        }

    def _container_items(self, business):
        if not business.has_products:
            return {"source": self._ledger_source, "data_status": "items_source_unavailable",
                    "items_source_available": False}
        # Use source order and original row identity. Do not attach unmatched claims (even for one container).
        products = [row for row in business.items if row.get("sku") or row.get("product_name")]
        rows = [
            row for row in products if (number := row.get("ledger_container_number"))
            and row["container_link_status"] != "conflict" and not business.inventory[number]["has_conflict"]
        ]
        numbers = list(dict.fromkeys(row["ledger_container_number"] for row in rows))
        issues = business.scope_issues(products)
        return {
            **self._display_items(rows),
            "source": self._ledger_source, "data_status": "ok", "items_source_available": True,
            "workspace_status": self.capabilities()["workspace_status"],
            "items_without_container": sum(not row.get("ledger_container_number") for row in products),
            "items_unassigned_count": len(products) - len(rows),
            "containers": numbers[:_INVENTORY_PREVIEW], "containers_truncated": len(numbers) > _INVENTORY_PREVIEW,
            "unique_containers": len(numbers),
            "validation_issues": issues[:12], "validation_issues_truncated": len(issues) > 12,
        }

    def _track_box(self, number, record):
        tracking = None
        if record["has_conflict"]:
            state = "link_conflict"
        elif record["multiple_movements"]:
            state = "ambiguous_voyage"
        elif number not in SANDBOX_NUMBERS:
            state = "unmapped"
        elif not self._sandbox_configured:
            state = "sandbox_not_configured"
        else:
            tracking = super().execute("track_container", number)
            state = tracking.get("data_status", "error")
            if state == "ok" and number in self._parsed:
                positions = get_associated_vessel(self._parsed[number])
                tracking = {**tracking, "ais_position": positions["ais_position"],
                            "container_position": positions["container_position"]}
        return {"ledger_container_number": number, "data_status": state,
                "sandbox_query_number": (tracking or {}).get("sandbox_query_number"),
                "error": ({k: tracking[k] for k in ("kind", "http_status", "code")
                           if k in tracking} if tracking is not None and state == "error" else None),
                "tracking": tracking if state == "ok" else None}

    def _track_inventory(self, business):
        inventory = business.inventory
        boxes = list(inventory)
        # Favor approved samples in the bounded tracking result while keeping unqueried boxes explicit.
        eligible = [number for number in boxes if self._sandbox_eligible(number, inventory[number])]
        eligible_set = set(eligible)
        order = [*eligible, *(number for number in boxes if number not in eligible_set)]
        shipments = [self._track_box(number, inventory[number]) for number in order[:BOX_LIMIT]]
        tracked = sum(row["data_status"] == "ok" for row in shipments)
        return {
            "source": self._ledger_source + " + Safecube Sandbox", "ledger_source": self._ledger_source,
            "simulated": True, "eta_comparable_to_ledger": False,
            "workspace_status": self.capabilities()["workspace_status"],
            "data_status": "no_tracking" if not tracked else "partial" if tracked < len(boxes) else "ok",
            "unique_container_count": len(boxes), "unique_containers": len(boxes),
            "containers": boxes[:_INVENTORY_PREVIEW], "containers_truncated": len(boxes) > _INVENTORY_PREVIEW,
            "shipments": shipments, "shipments_truncated": len(boxes) > len(shipments),
            "items_source_available": business.has_products,
            "sandbox_eligible_count": len(eligible),
            "saved_transport": [self._saved_transport(inventory[number]) for number in order[:BOX_LIMIT]
                                if not inventory[number]["has_conflict"] and not inventory[number]["multiple_movements"]],
        }

    def _display_items(self, items):
        data = self._items(items)
        page_items = items[data["item_offset"]:data["item_offset"] + data["item_limit"]]
        for display, full in zip(data["items"], page_items):
            for field in ("invoice_number", "contract_or_invoice_number", "loading_number", "container_link_status",
                          "container_source_ref", "source_ref"):
                if full.get(field) is not None:
                    display[field] = full[field]
        return data

    def _summary(self, business):
        base = get_ledger_summary(business.items)
        all_rows = [*business.items, *business.tracker_rows]
        for field, target in (("contract_number", "contract_count"), ("invoice_number", "invoice_count"),
                              ("contract_or_invoice_number", "business_reference_count")):
            base[target] = len({lookup_key(r.get(field)) for r in all_rows} - {""})
        stores = list({lookup_key(r.get("store")): r["store"] for r in all_rows if lookup_key(r.get("store"))}.values())
        return {"source": self._ledger_source, "data_status": "ok", **base,
                "stores": stores[:100], "store_count": len(stores), "stores_truncated": len(stores) > 100,
                "unique_container_count": len(business.inventory), "tracker_row_count": len(business.tracker_rows),
                "items_source_available": business.has_products, "validation_counts": dict(business.counts)}

    def _lookup(self, business, name, value):
        field = _FILTERS[name]
        items, tracker = business.scope(field, value)
        # A match against a deliberately untyped column is identified as such. Never treat an Invoice No as Contract No.
        reference_only = False
        if field == "contract_number" and not items and not tracker:
            items, tracker = business.scope("contract_or_invoice_number", value)
            reference_only = bool(items or tracker)
        if field == "store" and not items and not tracker:
            key = lookup_key(value)
            names = sorted({r["store"] for r in (*business.items, *business.tracker_rows)
                            if key and key in lookup_key(r.get("store"))})
            if names:
                return {"data_status": "ambiguous_store", "candidate_stores": names[:8], "source": self._ledger_source}
        boxes = business.scope_boxes(items, tracker)
        issues = business.scope_issues(items)
        # Querying a disputed explicit box can identify the evidence but never associates
        # the disputed items with it; direct external lookup remains a separate operation.
        if field == "container_number":
            number = container_number(value)
            if number:
                for issue in business.issues:
                    if issue["status"] == "conflict" and number in (
                        container_number(issue["tracker_value"]), container_number(issue["ledger_value"])):
                        if issue not in issues:
                            issues.append(issue)
        status = ("ok" if items or tracker or issues else "items_source_unavailable" if field == "sku" and
                  not business.has_sku else "not_found")
        data = {"source": self._ledger_source, "data_status": status, "query": value, **self._display_items(items),
                "containers": boxes[:BOX_LIMIT], "unique_containers": len(boxes),
                "items_source_available": business.has_sku if field == "sku" else business.has_products,
                "known_box_without_items": field == "container_number" and bool(tracker) and not items,
                "reference_only": reference_only, "validation_issues": issues[:12],
                "validation_issues_truncated": len(issues) > 12,
                "items_without_container": sum(not row["ledger_container_number"] for row in items),
                "tracker_record_count": len(tracker),
                "saved_transport": [{k: v for k, v in row.items() if k in (
                    "container_number", "contract_number", "invoice_number", "loading_number", "store", "carrier",
                    "vessel", "voyage_number", "eta", "transport_status", "data_updated_at", "source_ref")}
                    for row in tracker[:BOX_LIMIT]],
                "saved_transport_truncated": len(tracker) > BOX_LIMIT}
        if field == "container_number" and not data["saved_transport"]:
            entry = business.inventory.get(container_number(value))
            if entry and not entry["has_conflict"] and not entry["multiple_movements"]:
                data["saved_transport"] = [self._saved_transport(entry)]
        if name not in TRANSPORT_TOOLS or status != "ok":
            return data
        shipments = [self._track_box(number, business.inventory[number]) for number in boxes[:BOX_LIMIT]]
        tracked = sum(row["data_status"] == "ok" for row in shipments)
        final = ("no_tracking" if not tracked else "partial" if (tracked < len(boxes) or
                 issues or data["items_without_container"]) else "ok")
        return {**data, "source": self._ledger_source + " + Safecube Sandbox",
                "ledger_source": self._ledger_source, "simulated": True, "data_status": final,
                "eta_comparable_to_ledger": False, "shipments": shipments,
                "shipments_truncated": len(boxes) > len(shipments)}

    def execute(self, name, value=None):
        if self._cancelled.is_set():
            return {"data_status": "error", "error": "tool_timeout"}
        if name in WORKSPACE_TOOL_NAMES and value is not None:
            return {"data_status": "invalid_arguments", "error": "invalid_arguments"}
        if name == SOURCE_STATUS_TOOL:
            return {"source": "Workspace data sources", "data_status": "ok", **self.capabilities()}
        if name not in _FILTERS and name != SUMMARY_TOOL and name not in WORKSPACE_TOOL_NAMES:
            result = super().execute(name, value)
            if name not in ("track_container", "get_eta") or result.get("data_status") != "unmapped":
                return result
            try:
                inspected = self._lookup(self._business(), "query_by_container", value)
            except LedgerUnavailable:
                return result
            saved = inspected.get("saved_transport", [])
            if any(any(row.get(key) for key in ("vessel", "voyage_number", "eta", "transport_status",
                                                "pol", "pod", "data_updated_at")) for row in saved):
                return {**result, "saved_transport": saved, "simulated": False, "data_status": "unmapped",
                        "source": self._ledger_source, "validation_issues": inspected.get("validation_issues", [])}
            return result
        try:
            business = self._business()
        except LedgerUnavailable as error:
            return {"data_status": error.status, "error": error.status}
        if not business.ledger and not business.tracker:
            return {"data_status": "source_required", "error": "source_required"}
        if name == SUMMARY_TOOL:
            return self._summary(business) if value is None else {"data_status": "invalid_arguments"}
        if name == INVENTORY_TOOL:
            return self._inventory(business)
        if name == INVENTORY_ITEMS_TOOL:
            return self._container_items(business)
        if name == TRACK_INVENTORY_TOOL:
            return self._track_inventory(business)
        return self._lookup(business, name, value)
