"""Native Function Calling contract for read-only canonical queries."""

from copy import deepcopy
import json

from data_query import AGGREGATE_METRICS, FILTER_OPERATORS, QUERY_FIELDS, QUERY_SCOPES, TEXT_SEARCH_FIELDS, canonical_field


SHIPMENT_SCOPE_TOOL = "lookup_shipment_scope"
SHIPMENT_SCOPE_FIELDS = frozenset({"store", "store_name", "store_id", "contract_number", "invoice_number",
                                   "sku", "loading_number", "container_number", "vessel_name"})
SHIPMENT_SCOPE_OUTPUTS = frozenset({"container_numbers", "products"})
LOCAL_QUERY_TOOLS = frozenset({"inspect_data_sources", "query_records", "aggregate_records", "reconcile_records",
                               SHIPMENT_SCOPE_TOOL})
SCOPE = {"type": "string", "enum": sorted(QUERY_SCOPES),
         "description": "Use all for the entire workspace, products for SKU rows, containers for a status overview (one row per unique box, with ports, status, latest recorded ETA and update time by default); tracker for original tracker rows, monitoring only for the user-selected watchlist."}
FIELD = {"type": "string", "description": "Canonical column from the workspace field vocabulary."}
SCALAR = {"anyOf": [{"type": "string", "maxLength": 180}, {"type": "number"}, {"type": "boolean"}]}
FILTER = {"type": "object", "properties": {
    "field": FIELD, "op": {"type": "string", "enum": sorted(FILTER_OPERATORS),
        "description": "Use eq/in for exact values. contains searches recorded text labels as a literal case-insensitive substring; "
                       "not for IDs, dates, quantities or choosing between ambiguous entities."},
    "value": {"anyOf": [*SCALAR["anyOf"], {"type": "array", "maxItems": 20, "items": SCALAR}]},
}, "required": ["field"], "additionalProperties": False}
COMMON = {"scope": SCOPE, "source_ids": {"type": "array", "maxItems": 30, "items": {"type": "string", "maxLength": 90}},
          "filters": {"type": "array", "maxItems": 8, "items": FILTER}, "limit": {"type": "integer", "minimum": 1, "maximum": 50}}


def _function(name, description, properties, required=()):
    return {"type": "function", "function": {"name": name, "description": description, "parameters": {
        "type": "object", "properties": properties, "required": list(required), "additionalProperties": False,
    }}}


SCHEMAS = {entry["function"]["name"]: entry for entry in (
    _function("inspect_data_sources",
              "Inspect the ACTUAL imported business sheets, current revision and mapped/populated/empty fields. "
              "Use for current workspace data-source questions or to verify an unfamiliar field or source ID before filtering. "
              "Do not call it to answer textbook how-to questions.", {}),
    _function(SHIPMENT_SCOPE_TOOL,
              "Resolve one user-named store, contract, invoice, SKU, loading reference, box or vessel in the current "
              "uploaded sheets. Returns verified container_numbers by default, or products for associated cargo. "
              "Use query_records for chosen saved columns. Use the user's literal label. A unique store-name substring is accepted only "
              "if no exact match; ambiguity stays unresolved. Does not fetch live or Sandbox data.", {
                  "field": {"type": "string", "enum": sorted(SHIPMENT_SCOPE_FIELDS)},
                  "value": {"type": "string", "minLength": 1, "maxLength": 180},
                  "output": {"type": "string", "enum": sorted(SHIPMENT_SCOPE_OUTPUTS)},
              }, ("field", "value")),
    _function("query_records",
              "For container status/ports use scope=containers (omit fields for the full overview); for cargo lines use scope=products. Read matching records. Choose columns with fields (optional). Filters use {field,op,value}; "
              "op defaults to eq. For distinct counts or totals use aggregate_records. Stored transport is not live.", {
                  **COMMON,
                  "fields": {"type": "array", "minItems": 1, "maxItems": 12, "items": FIELD},
                  "offset": {"type": "integer", "minimum": 0, "maximum": 10000},
              }),
    _function("aggregate_records",
              "Count rows (metric=count, omit field), distinct_count or list_distinct (supply field), "
              "or sum quantity by original unit. Same optional filters as query_records. store resolves ID/name.", {
                  **COMMON, "metric": {"type": "string", "enum": sorted(AGGREGATE_METRICS)},
                  "field": FIELD, "group_by": {"type": "array", "maxItems": 2, "items": FIELD},
              }, ("metric",)),
    _function("reconcile_records",
              "Read-only cross-table validation: review warehouse relationships, present possible source conflicts or "
              "ambiguous association, including ETA conflicts with matching comparable definitions. "
              "For cross-checking every discrepancy pass {}. With a selector, field names the column that contains value (e.g. contract_number for a contract). To inspect discrepancies on a field across all rows, pass field without value.", {
                  "field": FIELD, "value": SCALAR, "source_ids": COMMON["source_ids"], "limit": COMMON["limit"],
              }),
)}


class QueryProtocolError(ValueError):
    pass


def native_query_schemas(names):
    return [deepcopy(value) for name, value in SCHEMAS.items() if name in names]


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise QueryProtocolError("duplicate arguments")
    return obj


def parse_query_args(name, raw):
    if name not in SCHEMAS or not isinstance(raw, str) or len(raw) > 6000:
        raise QueryProtocolError("invalid arguments")
    try:
        args = json.loads(raw, object_pairs_hook=_unique, parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
    except (ValueError, RecursionError):
        raise QueryProtocolError("invalid JSON") from None
    spec = SCHEMAS[name]["function"]["parameters"]
    if not isinstance(args, dict) or not set(args) <= set(spec["properties"]):
        raise QueryProtocolError("unexpected_keys__use_schema")
    if not set(spec["required"]) <= set(args):
        raise QueryProtocolError("missing_" + "_".join(sorted(set(spec["required"]) - set(args))))
    # Use the query engine's existing aliases; never silently drop a filter or broaden a scope.
    if "field" in args:
        args["field"] = canonical_field(args["field"]) or args["field"]
    for key in ("fields", "group_by"):
        if isinstance(args.get(key), list):
            args[key] = [canonical_field(v) or v for v in args[key]]

    if name == SHIPMENT_SCOPE_TOOL:
        field, value, output = args["field"], args["value"], args.get("output", "container_numbers")
        if (not isinstance(field, str) or field not in SHIPMENT_SCOPE_FIELDS or
                not isinstance(output, str) or output not in SHIPMENT_SCOPE_OUTPUTS or
                not isinstance(value, str) or not 0 < len(value.strip()) <= 180 or not value.strip().isprintable()):
            raise QueryProtocolError("invalid shipment lookup")
        return {**args, "value": value.strip()}
    if name == "reconcile_records":
        # An omitted value requests field-specific issues across the active scope.
        if args.get("value", "") is None:
            args.pop("value")
        if "value" in args and "field" not in args:
            raise QueryProtocolError("a value requires a field")
    if "scope" in args and (not isinstance(args["scope"], str) or args["scope"] not in QUERY_SCOPES):
        raise QueryProtocolError("invalid scope")
    if "metric" in args and (not isinstance(args["metric"], str) or args["metric"] not in AGGREGATE_METRICS):
        raise QueryProtocolError("invalid metric")
    if "field" in args and (not isinstance(args["field"], str) or args["field"] not in QUERY_FIELDS):
        raise QueryProtocolError("invalid field")
    for key, cap, items in (("fields", 12, QUERY_FIELDS), ("group_by", 2, QUERY_FIELDS), ("source_ids", 30, None)):
        if key not in args:
            continue
        value = args[key]
        if (not isinstance(value, list) or len(value) > cap or (key == "fields" and not value) or
                any(not isinstance(x, str) or not 0 < len(x) <= 90 or (items is not None and x not in items)
                    for x in value) or len(set(value)) != len(value)):
            raise QueryProtocolError("invalid_" + key + "__use_schema_values")
    for key, lowest, highest in (("limit", 1, 50), ("offset", 0, 10_000)):
        if key in args and (type(args[key]) is not int or not lowest <= args[key] <= highest):
            raise QueryProtocolError("invalid page")
    if "filters" in args:
        filters = args["filters"]
        if not isinstance(filters, list) or len(filters) > 8:
            raise QueryProtocolError("invalid filters")
        for item in filters:
            if isinstance(item, dict):
                item.setdefault("op", "eq")
                if "field" in item:
                    item["field"] = canonical_field(item["field"]) or item["field"]
            if (not isinstance(item, dict) or not {"field", "op"} <= set(item) <= {"field", "op", "value"} or
                    not isinstance(item["field"], str) or item["field"] not in QUERY_FIELDS or
                    not isinstance(item["op"], str) or item["op"] not in FILTER_OPERATORS):
                raise QueryProtocolError("invalid filter")
            if item["op"] == "contains" and (item["field"] not in TEXT_SEARCH_FIELDS or
                    not isinstance(item.get("value"), str) or not 2 <= len(item["value"].strip()) <= 180):
                raise QueryProtocolError("contains requires a real text label")
    if name == "query_records":
        # Valid larger requested pages are capped to match the existing product card.
        args["limit"] = min(args.get("limit", 18), 18)
    return args
