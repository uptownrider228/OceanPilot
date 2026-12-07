"""Pure, bounded queries over the current normalized workspace; no provider or filesystem calls."""

from collections import Counter, defaultdict
from collections.abc import Mapping
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import re

from internal_logistics import lookup_key
from source_business import container_number


# Public vocabulary. Legacy ingestion keys are aliases, not alternative business entities.
QUERY_FIELDS = (
    "container_number", "reported_container_number", "sku", "product_name", "quantity", "unit",
    "store", "store_id", "store_name", "contract_number", "invoice_number", "contract_or_invoice_number",
    "line_id", "shipment_id", "loading_number", "booking_number", "bill_of_lading_number",
    "carrier", "forwarder", "vessel_name", "voyage_number", "port_of_loading", "port_of_discharge",
    "transport_status", "shipment_date", "etd", "atd", "eta", "eta_original", "eta_latest", "ata",
    "data_updated_at", "note",
)
QUERY_SCOPES = ("all", "products", "containers", "monitoring", "tracker")
FILTER_OPERATORS = ("eq", "in", "contains", "is_empty", "is_not_empty", "gte", "lte")
AGGREGATE_METRICS = ("count", "distinct_count", "list_distinct", "sum")
_FIELD_SET = frozenset(QUERY_FIELDS)
_SCOPE_SET = frozenset(QUERY_SCOPES)
_DATE_FIELDS = frozenset(("shipment_date", "etd", "atd", "eta", "eta_original", "eta_latest", "ata", "data_updated_at"))
# A normalized substring finds candidate labels; it is not an identifier parser,
# a fuzzy match, or evidence that one returned entity was intended by the user.
TEXT_SEARCH_FIELDS = frozenset({"store", "store_name", "product_name", "carrier", "forwarder",
                                "vessel_name", "port_of_loading", "port_of_discharge", "transport_status", "note"})
_LEGACY = {
    "ledger_container_number": "container_number", "store": "store_name", "quantity_unit": "unit",
    "vessel": "vessel_name", "pol": "port_of_loading", "pod": "port_of_discharge",
    "ledger_original_eta": "eta_original", "ledger_latest_eta": "eta_latest",
    "original_eta": "eta_original", "latest_eta": "eta_latest",
    "actual_departure": "atd", "actual_arrival": "ata", "freight_forwarder": "forwarder",
}
_VALUE_KEYS = {
    "container_number": ("container_number", "ledger_container_number"),
    "store_name": ("store_name", "store"),
    "unit": ("unit", "quantity_unit"),
    "vessel_name": ("vessel_name", "vessel"),
    "port_of_loading": ("port_of_loading", "pol"),
    "port_of_discharge": ("port_of_discharge", "pod"),
    "eta_original": ("eta_original", "ledger_original_eta", "original_eta"),
    "eta_latest": ("eta_latest", "ledger_latest_eta", "latest_eta"),
    "forwarder": ("forwarder", "freight_forwarder"),
    "atd": ("atd", "actual_departure"),
    "ata": ("ata", "actual_arrival"),
}
_DEFAULT_FIELDS = ("container_number", "sku", "product_name", "quantity", "unit", "store_name",
                   "store_id", "contract_number", "vessel_name", "voyage_number", "eta", "eta_latest")
_MAX_FILTERS, _MAX_FIELDS, _MAX_PAGE = 8, 16, 50
_MAX_TEXT, _MAX_FILTER_TEXT, _MAX_VALUES = 300, 180, 25
_DISCOVERY_PREVIEW = 12
_ROLLUP_LABELS = frozenset(("total", "subtotal", "sub total", "grand total", "合计", "总计", "小计", "汇总"))
_CUSTOM_COLUMN = re.compile(r"custom_[0-9]{1,3}\Z")
_PRODUCT_KEY = ("sku", "product_name", "contract_number", "invoice_number", "container_number",
                "loading_number", "quantity", "unit", "store_id", "store_name", "voyage_number", "shipment_date")
PRODUCT_VIEW_FIELDS = ("sku", "product_name", "quantity", "unit", "contract_number", "invoice_number",
                       "contract_or_invoice_number", "loading_number", "store_name", "container_number")
PRODUCT_DETAIL_FIELDS = frozenset(("sku", "product_name", "quantity"))


CONTAINER_OVERVIEW = ("container_number", "port_of_loading", "port_of_discharge",
                      "transport_status", "eta_latest", "data_updated_at")
_TRANSPORT = frozenset((*CONTAINER_OVERVIEW, "carrier", "vessel_name", "voyage_number",
                        "eta", "eta_original", "ata", "atd", "etd"))


def _container_row(number, observations, columns):
    """Consolidate only like claims. Never choose a conflicting value by source or input order."""
    result, conflicts = {"container_number": number}, {}
    voyages = sorted({str(r["voyage_number"]) for r in observations if r.get("voyage_number")})
    for field in columns[1:]:
        claims = set()
        for row in observations:
            value = row.get(field)
            if field == "eta_latest" and _empty(value):
                value = row.get("eta")  # recorded estimate, never substitute the original plan
            if not _empty(value):
                claims.add(value)
        # Keep a source spelling while recognizing equivalent ports/status labels and
        # timestamps (e.g. UTC and the same instant given with a UTC offset).
        distinct = {}
        for v in sorted(claims, key=str):
            distinct.setdefault(_key(field, v) or v, v)
        ordered = list(distinct.values())
        if field == "data_updated_at" and len(ordered) > 1:
            times = [_date(v) for v in ordered]
            if all(times) and len({item[0] for item in times}) == 1:
                ordered = [max(zip(times, ordered))[1]]
        # Different known voyages cannot be assembled into one apparent shipment.
        result[field] = ordered[0] if len(ordered) == 1 and (len(voyages) < 2 or field == "data_updated_at") else None
        if len(ordered) > 1:
            conflicts[field] = ordered
    # Keep complete row lineage locally, compacted by source/sheet; not in the model prompt.
    sources = defaultdict(set)
    for row in observations:
        for ref in (row["source_ref"], row.get("container_source_ref") or {}):
            if type(ref.get("row")) is int:
                sources[(ref.get("file"), ref.get("sheet"))].add(ref["row"])
    result["origins"] = [{"file": f, "sheet": s, "rows": sorted(rows)} for (f, s), rows in sources.items()]
    result["conflicts"] = conflicts
    result["ambiguous_voyages"] = voyages if len(voyages) > 1 else []
    return result


def canonical_field(field):
    if not isinstance(field, str):
        return None
    canonical = field if field == "store" else _LEGACY.get(field, field)
    return canonical if canonical in _FIELD_SET else None


def _mapped_field(field):
    return _LEGACY.get(field, field) if isinstance(field, str) else None


def _clip(value):
    return value[:_MAX_TEXT] if isinstance(value, str) else value


def _empty(value):
    return value is None or value == ""


def _number(value):
    if type(value) not in (str, int, float):
        return None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() and -(10 ** 100) < number < 10 ** 100 else None


def _date(value):
    if not isinstance(value, str):
        return None
    try:
        if len(value) == 10:
            return "date", date.fromisoformat(value)
        parsed = datetime.fromisoformat(value)
        return ("timestamp-aware" if parsed.utcoffset() is not None else "timestamp-local"), parsed
    except (TypeError, ValueError):
        return None


def _key(field, value):
    if field == "container_number":
        return container_number(value) or ""
    if field == "quantity":
        return _number(value)
    if field in _DATE_FIELDS:
        return _date(value)
    return lookup_key(value)


def _value(row, field):
    if field == "store":
        return row.get("store_name") or row.get("store_id")
    return row.get(field)


def _valid_limit(limit):
    return type(limit) is int and 1 <= limit <= _MAX_PAGE


class QueryArguments(ValueError):
    def __init__(self, reason, field=None):
        super().__init__(reason)
        self.reason = reason
        self.field = field


class QueryEngine:
    """Normalized source observations at distinct grain + a vetted relationship snapshot.

    The same normalized row is represented once. Cross-source evidence never joins
    Cartesian products, and only a verified container link may fill a blank product row.
    """

    def __init__(self, snapshot, *, sources=None, monitor_numbers=(), generation=None):
        self.snapshot = snapshot
        self.generation = generation
        self.monitored = frozenset(number for raw in monitor_numbers if (number := container_number(raw)))
        self._sources = self._source_index(sources)
        self._sources_by_origin = {(s["purpose"], s["name"], s["sheet_name"]): key for key, s in self._sources.items()}
        self._disputed = frozenset(number for number, record in snapshot.inventory.items() if record.get("has_conflict"))
        self._records = tuple(
            self._project(row, purpose)
            for purpose, items in (("ledger", snapshot.items), ("tracker", snapshot.tracker_rows))
            for row in items
        )
        self._observed_by_source = defaultdict(set)
        for row in self._records:
            self._observed_by_source[row["source_ref"].get("source_id")].update(
                key for key in _FIELD_SET if not _empty(_value(row, key)) and key != "store")
        # Store-ID/name equivalences must be established from the selected data,
        # not inferred from table ordering, similar names, or an unverified user claim.
        self._store_ids = defaultdict(set)
        self._store_aliases = defaultdict(dict)
        self._store_id_values = {}
        self._record_counts = Counter()
        for row in self._records:
            self._record_counts[row["source_ref"].get("source_id")] += 1
            store_id, name = lookup_key(row.get("store_id")), lookup_key(row.get("store_name"))
            if store_id:
                label = row["store_id"]
                self._store_id_values[store_id] = min(self._store_id_values.get(store_id, label), label, key=str)
            if store_id and name:
                self._store_ids[name].add(store_id)
                aliases = self._store_aliases[store_id]
                labels = row["store_name"]
                aliases[name] = min(aliases.get(name, labels), labels, key=str)

    def _source_index(self, supplied):
        if supplied is None:
            supplied = getattr(self.snapshot, "source_metadata", ())
        if isinstance(supplied, Mapping):
            supplied = supplied.get("sources", ())
        if not supplied:
            roles = (("ledger", getattr(self.snapshot, "ledgers", (self.snapshot.ledger,))),
                     ("tracker", getattr(self.snapshot, "trackers", (self.snapshot.tracker,))))
            supplied = tuple((purpose, source) for purpose, entries in roles for source in entries if source is not None)
        result = {}
        for i, original in enumerate(supplied):
            purpose_hint = None
            if isinstance(original, tuple) and len(original) == 2:
                purpose_hint, original = original
            source = original if isinstance(original, Mapping) else {
                key: getattr(original, key, None) for key in (
                    "source_id", "id", "name", "file", "sheet", "sheet_name", "purpose", "kind", "revision",
                    "status", "header_row", "mapping", "headers", "mapped_fields", "available_fields", "rows")}
            source_id = source.get("source_id") or source.get("id") or f"source-{i + 1}"
            mapping = source.get("mapping") or {}
            mapped = {_mapped_field(key) for key in (*mapping, *(source.get("mapped_fields") or ()))}
            status = source.get("status") or "available"
            if status in ("ok", "connected", "active", "ready"):
                status = "available"
            raw_fields = (source.get("available_fields") or ())
            mapped.update(_mapped_field(key) for key in raw_fields)
            custom = {key for key in mapped if isinstance(key, str) and _CUSTOM_COLUMN.fullmatch(key)}
            # Legacy/in-memory sources have no header descriptor; declaration of a None value
            # nevertheless distinguishes a recognized but empty field from no mapped column.
            rows = source.get("rows")
            if isinstance(rows, (list, tuple)) and source.get("mapped_fields") is None and not mapping:
                mapped.update(_mapped_field(k) for row in rows for k in row)
            result[source_id] = {
                "source_id": source_id, "name": source.get("name") or source.get("file"),
                "sheet_name": source.get("sheet_name") or source.get("sheet"),
                "purpose": source.get("purpose") or purpose_hint,
                "kind": source.get("kind"), "revision": source.get("revision"),
                "status": status, "header_row": source.get("header_row"), "mapping": mapping,
                "headers": source.get("headers") or (), "mapped": frozenset(mapped & _FIELD_SET),
                "custom": frozenset(custom), "custom_available": frozenset(custom.intersection(raw_fields)),
            }
        return result

    def _project(self, raw, purpose):
        origin = dict(raw.get("source_ref") or raw.get("_origin") or {})
        src_id = origin.get("source_id") or self._sources_by_origin.get((purpose, origin.get("file"), origin.get("sheet")))
        source = self._sources.get(src_id, {})
        if src_id is not None:
            origin.setdefault("source_id", src_id)
        for key, value in (("purpose", purpose), ("revision", source.get("revision")), ("kind", source.get("kind"))):
            if value is not None:
                origin.setdefault(key, value)
        data = {"source_ref": origin, "purpose": purpose}
        for field in _FIELD_SET - {"store", "reported_container_number"}:
            value = next((raw.get(alias) for alias in _VALUE_KEYS.get(field, (field,))
                          if not _empty(raw.get(alias))), None)
            if value is not None:
                data[field] = value
        number = container_number(data.get("container_number"))
        provided = raw.get("source_container_input") or raw.get("container_number_raw")
        if provided or (number and raw.get("container_link_status") != "filled"):
            data["reported_container_number"] = provided or number
        if number in self._disputed or raw.get("container_link_status") == "conflict":
            data["container_disputed"] = True
        if number not in self._disputed and raw.get("container_link_status") != "conflict" and number:
            data["container_number"] = number
        else:
            data.pop("container_number", None)
        if purpose == "ledger" and not data.get("sku") and lookup_key(data.get("product_name")) in _ROLLUP_LABELS:
            data["rollup"] = True
        if status := raw.get("container_link_status"):
            data["relationship_status"] = status
        if ref := raw.get("container_source_ref"):
            data["container_source_ref"] = ref
        return data

    def _error(self, reason, field=None):
        return {"data_status": "invalid_arguments", "reason": reason,
                **({"field": field} if field else {}), "generation": self.generation}

    def _source_fields(self, source):
        observed = self._observed_by_source[source["source_id"]]
        mapped = source["mapped"] | observed
        if {"store_id", "store_name"} & mapped:
            mapped = mapped | {"store"}
        return mapped, observed

    def inspect_data_sources(self, *, include_names=False):
        catalog = []
        for source in self._sources.values():
            mapped, observed = self._source_fields(source)
            view = {key: source[key] for key in ("source_id", "purpose", "kind", "revision", "status", "header_row")}
            if include_names:
                view.update(name=source["name"], sheet_name=source["sheet_name"])
            view.update(mapped_fields=sorted((mapped | source["custom"]) - {"store"}),
                        available_fields=sorted(observed | source["custom_available"]),
                        empty_fields=sorted((mapped | source["custom"]) - observed - source["custom_available"] - {"store"})
                        if source["status"] == "available" else [],
                        record_count=self._record_counts[source["source_id"]] if source["status"] == "available" else None)
            catalog.append(view)
        available = sum(s["status"] == "available" for s in catalog)
        return {"data_status": ("no_sources" if not catalog else "source_unavailable" if not available else "ok"),
                "generation": self.generation, "sources": catalog,
                "partial": 0 < available < len(catalog), "relationships": dict(self.snapshot.counts)}

    def _schema(self, scope, source_ids, filters):
        if not isinstance(scope, str) or scope not in _SCOPE_SET:
            raise QueryArguments("unsupported_scope")
        if type(source_ids) not in (tuple, list) or len(source_ids) > 24 or any(
            not isinstance(key, str) or not key or len(key) > 120 for key in source_ids
        ):
            raise QueryArguments("invalid_source_ids")
        if type(filters) not in (tuple, list) or len(filters) > _MAX_FILTERS:
            raise QueryArguments("invalid_filters")
        criteria = []
        for condition in filters:
            if not isinstance(condition, dict) or set(condition) - {"field", "op", "value"}:
                raise QueryArguments("invalid_filter_shape")
            field = canonical_field(condition.get("field"))
            op, val = condition.get("op"), condition.get("value")
            if field is None:
                raise QueryArguments("unsupported_field")
            if not isinstance(op, str) or op not in FILTER_OPERATORS:
                raise QueryArguments("unsupported_filter_operation", field)
            if op in ("is_empty", "is_not_empty"):
                if val is not None:
                    raise QueryArguments("unexpected_filter_value", field)
                criteria.append((field, op, None))
                continue
            if op == "contains" and (field not in TEXT_SEARCH_FIELDS or not isinstance(val, str)
                                     or not 2 <= len(lookup_key(val)) <= _MAX_FILTER_TEXT):
                raise QueryArguments("contains_requires_text_label", field)
            values = val if op == "in" else (val,)
            if type(values) not in (tuple, list) or not 1 <= len(values) <= _MAX_VALUES or any(
                type(v) not in (str, int, float) or (isinstance(v, str) and (not v.strip() or len(v) > _MAX_FILTER_TEXT))
                for v in values
            ):
                raise QueryArguments("invalid_filter_value", field)
            equivalent = tuple(_key(field, v) for v in values)
            if any(k is None or k == "" for k in equivalent):
                raise QueryArguments("invalid_filter_value", field)
            if op in ("gte", "lte") and field not in _DATE_FIELDS | {"quantity"}:
                raise QueryArguments("range_requires_date_or_quantity", field)
            criteria.append((field, op, equivalent))
        return criteria

    def _selection(self, scope, source_ids):
        missing = [s for s in source_ids if s not in self._sources]
        active = [s for sid, s in self._sources.items() if not source_ids or sid in source_ids]
        potential = [s for s in active if scope not in ("products", "tracker") or
                     s["purpose"] == ("ledger" if scope == "products" else "tracker")]
        available = [s for s in potential if s["status"] == "available"]
        metadata = {"scope": scope, "generation": self.generation,
                    "source_ids": [s["source_id"] for s in available],
                    "partial": len(potential) != len(available)}
        if missing:
            return "source_not_found", [], set(), metadata
        if not active:
            return "no_sources", [], set(), metadata
        if not potential:
            return "field_missing", [], set(), metadata
        if not available:
            return "source_unavailable", [], set(), metadata
        wanted = frozenset(s["source_id"] for s in available)
        rows = [r for r in self._records if r["source_ref"].get("source_id") in wanted
                and (scope != "products" or not r.get("rollup"))]
        declared = set().union(*(self._source_fields(source)[0] for source in available))
        if scope in ("containers", "monitoring"):
            if "container_number" not in declared:
                return "field_missing", [], declared, metadata
            valid = [r for r in rows if r.get("container_number")]
            if not valid and rows:
                if any(r.get("container_disputed") for r in rows):
                    return "ambiguous_relationship", [], declared, {**metadata, "field": "container_number"}
                return "field_empty", [], declared, metadata
            rows = [r for r in valid if scope != "monitoring" or r["container_number"] in self.monitored]
        return "ok", rows, declared, metadata

    def _match(self, row, field, op, target):
        value = _value(row, field)
        if field in ("store", "store_name") and op in ("eq", "in", "contains"):
            name = lookup_key(row.get("store_name"))
            store_id = lookup_key(row.get("store_id"))
            # A store-name alias is eligible only if a workbook actually pairs it
            # with this one ID. Do not fabricate associations from similar names.
            labels = {name} if name else set()
            labels.update(label for label in self._store_aliases.get(store_id, ())
                          if len(self._store_ids[label]) == 1)
            if op == "contains":
                return any(target[0] in label for label in labels)
            if labels.intersection(target):
                return True
            if field == "store":
                return store_id in target
        if op in ("is_empty", "is_not_empty"):
            if field == "container_number" and row.get("container_disputed"):
                return False  # Conflicting number evidence is neither missing nor confirmed.
            source = self._sources.get(row["source_ref"].get("source_id"))
            if source is None or field not in self._source_fields(source)[0]:
                return False
            return _empty(value) if op == "is_empty" else not _empty(value)
        if _empty(value):
            return False
        key = _key(field, value)
        if op in ("eq", "in"):
            return key in target
        if op == "contains":
            return target[0] in key
        if key is None:
            return False
        reference = target[0]
        if field in _DATE_FIELDS:
            if key[0] != reference[0]:
                return False  # Do not invent timezone or time-of-day.
            key, reference = key[1], reference[1]
        return key >= reference if op == "gte" else key <= reference

    def _text_discovery(self, rows, criteria):
        """Report candidate cardinality independently of projected rows and pagination."""
        checks = []
        for field in dict.fromkeys(field for field, op, _ in criteria if op == "contains"):
            if field in {"store", "store_name"}:
                entries, unresolved, lower, upper = self._store_groups(rows)
                candidates = [{key: _clip(entry[key]) for key in ("store_id", "store_name")} for entry in entries]
                count = upper if lower == upper and not unresolved else None
                ambiguous = unresolved > 0 or lower != upper or upper > 1
            else:
                candidates_by_key = {}
                for row in rows:
                    if (raw := _value(row, field)) is not None and (key := lookup_key(raw)):
                        candidates_by_key.setdefault(key, _clip(raw))
                candidates = [candidates_by_key[key] for key in sorted(candidates_by_key)]
                count = len(candidates)
                ambiguous = count > 1
            checks.append({"field": field, "candidate_count": count, "ambiguous": ambiguous,
                           "candidates": candidates[:_DISCOVERY_PREVIEW],
                           "truncated": len(candidates) > _DISCOVERY_PREVIEW})
        return checks

    def _filtered(self, scope, source_ids, criteria, *, required=()):
        status, rows, declared, metadata = self._selection(scope, source_ids)
        if status != "ok":
            return status, [], metadata
        for field in dict.fromkeys((*required, *(f for f, _, _ in criteria))):
            if field not in declared:
                return "field_missing", [], {**metadata, "field": field}
        for field, op, _ in criteria:
            if op not in ("is_empty", "is_not_empty") and rows and all(_empty(_value(r, field)) for r in rows):
                if field == "container_number" and any(r.get("container_disputed") for r in rows):
                    return "ambiguous_relationship", [], {**metadata, "field": field}
                return "field_empty", [], {**metadata, "field": field}
        if criteria:
            rows = [row for row in rows if all(self._match(row, *criterion) for criterion in criteria)]
            discovery = self._text_discovery(rows, criteria)
            if discovery:
                metadata["text_discovery"] = discovery
        return ("ok" if rows else "no_matches"), rows, metadata

    def _fields_projected(self, fields):
        return tuple(dict.fromkeys(field for field in fields if field not in ("store", "reported_container_number")))

    def _lineage(self, fields, source_ids):
        wanted = set(self._fields_projected(fields))
        result = {}
        for source_id in source_ids:
            source = self._sources[source_id]
            mapped = []
            for alias, index in source["mapping"].items():
                field = _mapped_field(alias)
                if field not in wanted or type(index) is not int or index < 0:
                    continue
                headers = source["headers"]
                mapped.append({"field": field, "column": index + 1,
                               "header": _clip(headers[index]) if index < len(headers) else None})
            if mapped:
                result[source_id] = mapped
        return result

    def query_records(self, *, scope="all", source_ids=(), filters=(), fields=(), limit=20, offset=0):
        try:
            criteria = self._schema(scope, source_ids, filters)
            if not _valid_limit(limit) or type(offset) is not int or not 0 <= offset <= 200_000:
                raise QueryArguments("invalid_pagination")
            if type(fields) not in (tuple, list) or len(fields) > _MAX_FIELDS:
                raise QueryArguments("invalid_projection")
            projection = tuple(dict.fromkeys(map(canonical_field, fields))) if fields else _DEFAULT_FIELDS
            if None in projection:
                raise QueryArguments("unsupported_field")
            # The scope describes the returned entity, not the sheet to read. For legacy
            # callers a box + transport-only projection also describes a container view.
            box_grain = (scope in ("containers", "monitoring") or
                         scope == "all" and fields and "container_number" in projection
                         and set(projection) <= _TRANSPORT and len(projection) > 1)
            if box_grain:
                if fields and not set(projection) <= _TRANSPORT:
                    raise QueryArguments("use_products_or_tracker_for_source_rows")
                projection = (tuple(dict.fromkeys(("container_number", *projection))) if fields
                              else CONTAINER_OVERVIEW)
                entity_scope = "monitoring" if scope == "monitoring" else "containers"
                status, matches, metadata = self._filtered(entity_scope, source_ids, criteria)
                groups = {r["container_number"]: [] for r in matches if not r.get("rollup")}
                # Filter which boxes qualify, not which evidence survives reconciliation.
                if groups:
                    for row in self._records:
                        if (row.get("container_number") in groups and not row.get("rollup")
                                and row["source_ref"].get("source_id") in metadata["source_ids"]):
                            groups[row["container_number"]].append(row)
                page = sorted(groups)[offset:offset + limit]
                return {"data_status": status, **metadata, "grain": "container",
                        "has_product_view": False, "projection": list(projection),
                        "records": [_container_row(n, groups[n], projection) for n in page],
                        "matched_rows": len(groups), "offset": offset,
                        "next_offset": offset + limit if offset + limit < len(groups) else None}
            status, rows, metadata = self._filtered(scope, source_ids, criteria)
            available = set().union(*(self._source_fields(self._sources[s])[0] for s in metadata["source_ids"]))
            field_status = {field: "field_missing" if field not in available else
                            "available" if any(not _empty(_value(row, field)) for row in rows) else
                            "ambiguous_relationship" if (field == "container_number" and
                                                         any(row.get("container_disputed") for row in rows)) else "field_empty"
                            for field in projection}
            if status == "ok" and fields:
                if all(state == "field_missing" for state in field_status.values()):
                    status = "field_missing"
                elif all(state != "available" for state in field_status.values()):
                    status = ("ambiguous_relationship" if "ambiguous_relationship" in field_status.values()
                              else "field_empty")
            page = rows[offset:offset + limit]
            records = [{**{field: _clip(_value(row, field)) for field in projection},
                        "source_ref": row["source_ref"],
                        **{field: row[field] for field in ("container_source_ref", "relationship_status")
                           if field in row and {"container_number", "reported_container_number"} & set(projection)}}
                       for row in page]
            next_offset = offset + len(page)
            # Same matched rows, same source generation, same order. Keep this
            # local display projection separate from the tool's requested fields.
            display = {"has_product_view": False}
            if (status == "ok" and page and PRODUCT_DETAIL_FIELDS.intersection(projection)
                    and all(row["purpose"] == "ledger" for row in rows)):
                display["has_product_view"] = True
                display["product_view_rows"] = [
                    {**{field: _clip(_value(row, field)) for field in PRODUCT_VIEW_FIELDS},
                     "source_ref": row["source_ref"]}
                    for row in page
                ]
            return {"data_status": status, **metadata, "records": records, "matched_rows": len(rows),
                    "offset": offset, "next_offset": next_offset if next_offset < len(rows) else None,
                    "projection": list(projection), "field_status": field_status,
                    "field_lineage": self._lineage(projection, metadata.get("source_ids", [])), **display}
        except QueryArguments as error:
            return self._error(error.reason, error.field)

    def _store_groups(self, rows):
        groups = {}
        ambiguous = 0
        filtered_ids = set()
        unlabeled = set()
        name_only = set()
        for row in rows:
            stored_id, name = row.get("store_id"), row.get("store_name")
            id_key, name_key = lookup_key(stored_id), lookup_key(name)
            if not id_key and name_key:
                choices = self._store_ids.get(name_key, ())
                if len(choices) == 1:
                    id_key = next(iter(choices))
                elif len(choices) > 1:
                    ambiguous += 1
                    continue  # Name-only assignment ambiguous; don't add a third confirmed store.
            if id_key:
                labels = self._store_aliases.get(id_key, {})
                key = ("id", id_key)
                group = groups.setdefault(key, {"store_id": stored_id or self._store_id_values.get(id_key),
                                                 "store_name": name, "matched_rows": 0})
                if not group["store_id"] and stored_id:
                    group["store_id"] = stored_id
                if not group["store_name"] and labels:
                    group["store_name"] = labels[sorted(labels)[0]]
                filtered_ids.add(id_key)
                if not labels and not name_key:
                    unlabeled.add(id_key)
            elif name_key:
                name_only.add(name_key)
                key = ("name", name_key)
                group = groups.setdefault(key, {"store_id": None, "store_name": name, "matched_rows": 0})
            else:
                continue
            group["matched_rows"] += 1
        upper = len(groups)
        lower = upper - min(len(unlabeled & filtered_ids), len(name_only))
        return [groups[k] for k in sorted(groups)], ambiguous, lower, upper

    @staticmethod
    def _quantity_identity(row):
        line = lookup_key(row.get("line_id"))
        shipment = next(((field, lookup_key(row[field])) for field in
                         ("shipment_id", "contract_number", "invoice_number", "bill_of_lading_number", "booking_number")
                         if lookup_key(row.get(field))), None)
        if line and shipment:
            return shipment, line
        return None

    def _quantity_totals(self, rows):
        totals, labels = defaultdict(Decimal), {}
        unknown_unit = missing_quantity = duplicated = rollup = 0
        by_explicit_identity = defaultdict(list)
        seen_fingerprints = defaultdict(set)
        uncertain_fingerprint = set()
        contributions = []
        for row in rows:
            if row["purpose"] != "ledger" or not (row.get("sku") or row.get("product_name")):
                continue  # Transport summaries are never quantity evidence.
            if row.get("rollup"):
                rollup += 1
                continue  # Explicit subtotal/total lines are not products.
            raw_quantity = row.get("quantity")
            quantity = _number(raw_quantity)
            unit = lookup_key(row.get("unit"))
            if quantity is None:
                missing_quantity += 1
                continue
            if not unit:
                unknown_unit += 1
                continue
            labels[unit] = min(labels.get(unit, row["unit"]), row["unit"], key=str)
            if identity := self._quantity_identity(row):
                by_explicit_identity[identity].append((row, unit, quantity))
            else:
                fingerprint = tuple(_key(field, row.get(field)) for field in _PRODUCT_KEY)
                source_id = row["source_ref"].get("source_id")
                if seen_fingerprints[fingerprint] and source_id not in seen_fingerprints[fingerprint]:
                    uncertain_fingerprint.add(fingerprint)
                seen_fingerprints[fingerprint].add(source_id)
                contributions.append((unit, quantity, fingerprint))
        conflicts = 0
        for same in by_explicit_identity.values():
            signatures = {(lookup_key(r.get("sku")), lookup_key(r.get("product_name")), u, q) for r, u, q in same}
            if len(signatures) != 1:
                conflicts += len(same)
                continue
            duplicated += len(same) - 1
            _, unit, quantity = same[0]
            totals[unit] += quantity
        ambiguous = 0
        for unit, quantity, fingerprint in contributions:
            if fingerprint in uncertain_fingerprint:
                ambiguous += 1
            else:
                totals[unit] += quantity
        return {"value": None, "quantity_by_unit": {labels[k]: format(totals[k], "f") for k in sorted(totals)},
                "deduplicated_rows": duplicated, "excluded_rollup_rows": rollup,
                "missing_quantity_rows": missing_quantity,
                "missing_unit_rows": unknown_unit, "ambiguous_quantity_rows": ambiguous,
                "conflicting_quantity_rows": conflicts}

    def _base_aggregate(self, rows, metric, field, limit, *, count_rows=len):
        if metric == "count":
            count = count_rows(rows)
            return {"value": count, "value_count": count}
        if metric == "sum":
            return self._quantity_totals(rows)
        if field == "store":
            entries, ambiguous, lower, upper = self._store_groups(rows)
            exact = upper if lower == upper else None
            return {"value": exact, "value_count": exact, "values": entries[:limit], "truncated": len(entries) > limit,
                    "ambiguous_store_rows": ambiguous, "store_count_lower_bound": lower,
                    "store_count_upper_bound": upper}
        by_key = {}
        for row in rows:
            v = _value(row, field)
            if not _empty(v) and (key := _key(field, v)) not in ("", None):
                by_key.setdefault(key, _clip(v))
        values = [by_key[key] for key in sorted(by_key, key=lambda x: str(x))]
        return {"value": len(values), "value_count": len(values), "values": values[:limit], "truncated": len(values) > limit}

    def aggregate_records(self, *, scope="all", source_ids=(), filters=(), metric="distinct_count",
                          field=None, group_by=(), limit=25):
        try:
            criteria = self._schema(scope, source_ids, filters)
            if not isinstance(metric, str) or metric not in AGGREGATE_METRICS:
                raise QueryArguments("unsupported_aggregate_metric")
            if not _valid_limit(limit):
                raise QueryArguments("invalid_pagination")
            canonical = canonical_field(field)
            if (canonical is None and (metric != "count" or field is not None)) or (
                canonical is not None and metric == "count"
            ):
                raise QueryArguments("aggregate_field_required" if metric != "count" else "count_counts_rows_only")
            if metric == "sum" and canonical != "quantity":
                raise QueryArguments("sum_only_supports_quantity")
            if type(group_by) not in (tuple, list) or len(group_by) > 2:
                raise QueryArguments("invalid_groups")
            groups = tuple(dict.fromkeys(map(canonical_field, group_by)))
            if None in groups:
                raise QueryArguments("unsupported_group_field")
            required = (*groups, *((canonical,) if canonical else ()))
            status, rows, metadata = self._filtered(scope, source_ids, criteria, required=required)
            box_count = scope in ("containers", "monitoring") and metric == "count"
            count_rows = (lambda selection: len({r["container_number"] for r in selection})) if box_count else len
            output = {"data_status": status, **metadata, "field": canonical, "metric": metric,
                      "grain": "container" if box_count else "source_row", "matched_rows": count_rows(rows)}
            if canonical == "container_number":
                output["disputed_container_count"] = len({n for r in rows
                    if (n := container_number(r.get("reported_container_number"))) in self._disputed})
            if status == "no_matches":
                return {**output, "value": 0 if metric != "sum" else None, "values": [], "groups": []}
            if status != "ok":
                return {**output, "value": None, "values": [], "groups": []}
            if canonical and all(_empty(_value(row, canonical)) for row in rows):
                unavailable = ("ambiguous_relationship" if canonical == "container_number" and
                               any(row.get("container_disputed") for row in rows) else "field_empty")
                return {**output, "data_status": unavailable, "value": None, "values": [], "groups": []}
            if groups and any(all(_empty(_value(row, group)) for row in rows) for group in groups):
                return {**output, "data_status": "field_empty", "value": None, "values": [], "groups": []}
            result = self._base_aggregate(rows, metric, canonical, limit, count_rows=count_rows)
            by_group = defaultdict(list)
            labels = {}
            if groups:
                unassigned = 0
                for row in rows:
                    values = []
                    for group in groups:
                        if group == "store":
                            identity = self._store_groups((row,))[0]
                            if not identity:
                                values.append((None, None))
                                continue
                            entity = {k: identity[0][k] for k in ("store_id", "store_name")}
                            id_key, name_key = lookup_key(entity["store_id"]), lookup_key(entity["store_name"])
                            resolved = self._store_ids.get(name_key, ())
                            if id_key or len(resolved) == 1:
                                values.append((("id", id_key or next(iter(resolved))), entity))
                            else:
                                values.append((("name", name_key) if name_key else None, entity))
                        else:
                            value = _value(row, group)
                            values.append((_key(group, value), _clip(value)))
                    group_key = tuple(key for key, _ in values)
                    if any(_empty(v) for v in group_key):
                        unassigned += 1
                        continue
                    by_group[group_key].append(row)
                    item = {name: value for name, (_, value) in zip(groups, values)}
                    if group_key not in labels or ("store" in groups and not labels[group_key]["store"]["store_id"]
                                                         and item["store"]["store_id"]):
                        labels[group_key] = item
                result["unassigned_group_rows"] = unassigned
                result["groups"] = [{"group": labels[k], "matched_rows": count_rows(by_group[k]),
                                     **self._base_aggregate(by_group[k], metric, canonical, limit, count_rows=count_rows)}
                                    for k in sorted(by_group, key=lambda k: tuple(str(v) for v in k))[:limit]]
                result["group_count"] = len(by_group)
                result["groups_truncated"] = len(by_group) > limit
            if (result.get("ambiguous_quantity_rows") or result.get("conflicting_quantity_rows") or
                result.get("ambiguous_store_rows") or (canonical == "store" and result["value"] is None)):
                # Some confirmed rows/totals may still be usable; their scope stays explicit.
                output["data_status"] = "ambiguous_relationship"
            return {**output, **result}
        except QueryArguments as error:
            return self._error(error.reason, error.field)

    def reconcile_records(self, *, field=None, value=None, source_ids=(), limit=20):
        try:
            self._schema("all", source_ids, ())
            if not _valid_limit(limit):
                raise QueryArguments("invalid_pagination")
            canonical = canonical_field(field)
            if field is not None and canonical is None:
                raise QueryArguments("unsupported_field")
            # Reconciliation compares the two physically reported values of this field.
            # This alias is deliberately scoped to reconciliation, never inventory counting.
            reported = canonical == "reported_container_number"
            if reported:
                canonical = "container_number"
            if value is not None and (not canonical or not isinstance(value, str) or not value.strip()
                                      or len(value) > _MAX_FILTER_TEXT):
                raise QueryArguments("invalid_filter_value", canonical)
            comparison_key = lookup_key if reported else lambda raw: _key(canonical, raw)
            target = comparison_key(value) if value is not None else None
            if value is not None and target in (None, ""):
                raise QueryArguments("invalid_filter_value", canonical)
            status, _, _, metadata = self._selection("all", source_ids)
            if status != "ok":
                return {"data_status": status, **metadata, "issues": [], "counts": {}, "issues_total": 0}
            validation = self.snapshot.validation()
            allowed = set(metadata["source_ids"])
            def relevant(issue):
                refs = {(issue.get(role) or {}).get("source_id") for role in ("ledger", "tracker")}
                if source_ids and not refs.intersection(allowed):
                    return False
                issue_field = canonical_field(issue.get("field"))
                if canonical and canonical != issue_field and canonical not in issue:
                    return False
                if value is None:
                    return True
                candidates = (issue.get(canonical),) if canonical != issue_field else (
                    issue.get(canonical), issue.get("ledger_value"), issue.get("tracker_value"))
                return any(comparison_key(part) == target for part in candidates if not _empty(part))
            matches = [entry for entry in validation["issues"] if relevant(entry)]
            scoped = bool(source_ids or canonical or value)
            counts = (dict(Counter(entry["status"] for entry in matches)) if scoped else validation["counts"])
            total = len(matches) if scoped else validation.get("total_issues", len(matches))
            return {"data_status": "ok" if matches or not scoped else "no_matches", **metadata,
                    "issues": matches[:limit], "counts": counts, "issues_total": total,
                    "truncated": len(matches) > limit or validation.get("issues_truncated", False)}
        except QueryArguments as error:
            return self._error(error.reason, error.field)
