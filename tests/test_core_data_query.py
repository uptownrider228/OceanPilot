"""Independent deterministic query contracts, with synthetic sources only."""

from tempfile import TemporaryDirectory
import unittest

from source_catalog import SourceCatalog
from data_query import QueryEngine
from source_business import BusinessSnapshot, SourceRows


BOX_A, BOX_B, BOX_C = "MSCU1234567", "OOLU7654321", "CMAU5050505"


def source(role, ident, rows, **kwargs):
    spec = {"purpose": role, "source_id": ident, "revision": 4,
            "mapping": {}, "headers": (), **kwargs}
    return SourceRows("xlsx", ident + ".xlsx", ident + "-sheet",
                      [{"source_row": i, **row} for i, row in enumerate(rows, 2)], **spec)


def engine(*, ledger=(), tracker=(), **kwargs):
    return QueryEngine(BusinessSnapshot(ledgers=ledger, trackers=tracker), generation=8, **kwargs)


class DynamicDataQueryTests(unittest.TestCase):
    def test_tracker_only_valid_for_counts_and_metadata(self):
        tracker = source("tracker", "inventory", [
            {"container_number": BOX_A, "store": "North", "store_id": "01", "vessel": "Sample"},
            {"container_number": BOX_A, "store": "North", "store_id": "01"},
            {"container_number": BOX_B, "store": "South", "store_id": "02"},
        ])
        e = engine(tracker=(tracker,), monitor_numbers=(BOX_B,))
        self.assertEqual(e.aggregate_records(field="container_number")["value"], 2)
        self.assertEqual(e.aggregate_records(field="container_number", scope="monitoring")["values"], [BOX_B])
        self.assertEqual(e.aggregate_records(field="store")["value"], 2)
        self.assertEqual(e.query_records(scope="products")["data_status"], "field_missing")
        self.assertEqual(e.inspect_data_sources()["sources"][0]["purpose"], "tracker")

    def test_deduplicates_multi_tab_boxes_and_store_links_without_rank_order(self):
        ledger = source("ledger", "goods", [{"ledger_container_number": BOX_A, "store": "North", "sku": "0001"},
                                           {"ledger_container_number": BOX_C, "store": "East", "sku": "0123"}])
        a = source("tracker", "a", [{"container_number": BOX_A, "store": "North", "store_id": "01"}])
        b = source("tracker", "b", [{"container_number": BOX_B, "store": "West", "store_id": "02"}])
        first, swapped = engine(ledger=(ledger,), tracker=(a, b)), engine(ledger=(ledger,), tracker=(b, a))
        for e in (first, swapped):
            self.assertEqual(e.aggregate_records(field="container_number")["values"], sorted((BOX_A, BOX_B, BOX_C)))
            stores = e.aggregate_records(field="store")
            self.assertEqual(stores["value"], 3)
            self.assertEqual([x["store_name"] for x in stores["values"]], ["North", "West", "East"])
            self.assertEqual(e.query_records(source_ids=["b"], fields=["store_name"])["records"][0]["store_name"], "West")

    def test_does_not_add_unlinked_store_identifier_and_name_as_confirmed_two(self):
        ledger = source("ledger", "orders", [{"sku": "0001", "store": "Name"}])
        tracker = source("tracker", "tracker", [{"container_number": BOX_A, "store_id": "010"}])
        result = engine(ledger=(ledger,), tracker=(tracker,)).aggregate_records(field="store")
        self.assertEqual(result["data_status"], "ambiguous_relationship")
        self.assertIsNone(result["value"])
        self.assertEqual((result["store_count_lower_bound"], result["store_count_upper_bound"]), (1, 2))

    def test_linked_and_duplicated_store_names_keep_ids_distinct(self):
        tracker = source("tracker", "shipments", [
            {"container_number": BOX_A, "store": "North", "store_id": "01"},
            {"container_number": BOX_B, "store": "North", "store_id": "02"},
        ])
        ledger = source("ledger", "goods", [{"sku": "0001", "store": "North"}])
        e = engine(tracker=(tracker,), ledger=(ledger,))
        result = e.aggregate_records(field="store")
        self.assertEqual(result["value"], 2)
        self.assertEqual(result["data_status"], "ambiguous_relationship")
        self.assertEqual(result["ambiguous_store_rows"], 1)
        self.assertEqual(e.aggregate_records(field="store_name")["value"], 1)
        groups = e.aggregate_records(metric="count", group_by=["store"])
        self.assertEqual(groups["group_count"], 2)
        self.assertEqual(groups["unassigned_group_rows"], 1)

    def test_counts_actual_rows_and_sum_is_per_unit_with_overlap_protection(self):
        lines = [
            {"line_id": "0001", "contract_number": "C1", "sku": "0019", "quantity": 7, "quantity_unit": "CTN"},
            {"anonymous": "yes", "sku": "0049", "quantity": 13, "quantity_unit": "PCS"},
        ]
        a = source("ledger", "a", lines + [
            {"sku": "0002", "quantity": 0.1, "quantity_unit": "KG"},
            {"sku": "0003", "quantity": 0.2, "quantity_unit": "kg"},
            {"sku": "0004", "quantity": 8},
        ])
        b = source("ledger", "b", lines)
        summary = source("tracker", "container-summaries", [
            {"container_number": BOX_A, "sku": "0019", "quantity": 500, "quantity_unit": "CTN"}])
        e = engine(ledger=(a, b), tracker=(summary,))
        self.assertEqual(e.aggregate_records(scope="products", metric="count")["value"], 7)
        result = e.aggregate_records(metric="sum", field="quantity")
        self.assertEqual(result["data_status"], "ambiguous_relationship")
        self.assertEqual(result["quantity_by_unit"], {"CTN": "7", "KG": "0.3"})
        self.assertEqual((result["deduplicated_rows"], result["ambiguous_quantity_rows"], result["missing_unit_rows"]), (1, 2, 1))

    def test_contract_and_invoice_not_aliases_and_same_contract_can_have_multiple_boxes(self):
        ledger = source("ledger", "lines", [
            {"sku": "001", "contract_number": "A", "ledger_container_number": BOX_A},
            {"sku": "002", "contract_number": "A", "ledger_container_number": BOX_B},
            {"sku": "003", "contract_number": "B", "ledger_container_number": BOX_B, "invoice_number": "A"},
        ])
        e = engine(ledger=(ledger,))
        aggregate = e.aggregate_records(field="container_number", group_by=["contract_number"])
        self.assertEqual([(g["group"], g["value"]) for g in aggregate["groups"]],
                         [({"contract_number": "A"}, 2), ({"contract_number": "B"}, 1)])
        product = e.query_records(filters=[{"field": "invoice_number", "op": "eq", "value": "A"}], fields=["sku"])
        self.assertEqual([r["sku"] for r in product["records"]], ["003"])

    def test_absent_empty_no_matches_unavailable_and_uninitialized(self):
        a = source("ledger", "a", [{"sku": "001", "store": None, "ledger_container_number": None}],
                   mapping={"sku": 0, "ledger_container_number": 1, "store": 2},
                   headers=("SKU", "Container", "Store"), header_row=1)
        e = engine(ledger=(a,))
        self.assertEqual(e.aggregate_records(field="store")["data_status"], "field_empty")
        self.assertEqual(e.aggregate_records(field="container_number")["data_status"], "field_empty")
        self.assertEqual(e.aggregate_records(field="eta")["data_status"], "field_missing")
        self.assertEqual(e.query_records(filters=[{"field": "sku", "op": "eq", "value": "1"}])["data_status"], "no_matches")
        self.assertEqual(e.query_records(filters=[{"field": "store", "op": "is_empty"}])["matched_rows"], 1)
        self.assertEqual(e.query_records(source_ids=["different-workspace"])["data_status"], "source_not_found")
        self.assertEqual(engine().query_records()["data_status"], "no_sources")
        unavailable = QueryEngine(BusinessSnapshot(source_metadata=({
            "source_id": "gone", "purpose": "tracker", "kind": "xlsx", "status": "unavailable"
        },)))
        self.assertEqual(unavailable.query_records()["data_status"], "source_unavailable")

    def test_catalog_metadata_does_not_treat_normalized_null_defaults_as_mapped_columns(self):
        with TemporaryDirectory() as tmp:
            _, profile, _ = SourceCatalog(tmp, feishu_enabled=False).get(None)
            draft = profile.upload("fixture.csv", b"Container No.,Vessel,Voyage\nMSCU1234567,Sample,VA-1")
            profile.connect(draft["draft_id"], draft["sheets"][0]["id"], "tracker", None)
            actual = profile.query_inventory()
            e = QueryEngine(actual["snapshot"], sources=actual["sources"], generation=actual["generation"])
            self.assertEqual(e.aggregate_records(field="store")["data_status"], "field_missing")
            self.assertEqual(e.aggregate_records(field="store_name")["data_status"], "field_missing")
            metadata = e.inspect_data_sources()["sources"][0]
            self.assertNotIn("store_name", metadata["mapped_fields"])
            self.assertNotIn("store_name", metadata["empty_fields"])

    def test_lineage_and_eta_definition_and_safe_datetime_comparisons(self):
        tracker = source("tracker", "eta", [{"container_number": BOX_A, "eta": "2026-12-01",
                                             "latest_eta": "2026-12-03T03:00:00Z", "original_eta": "2026-12-02",
                                             "ata": "2026-12-04"}],
                         mapping={"container_number": 4, "original_eta": 2, "latest_eta": 3, "ata": 1},
                         headers=("No", "实际到港", "原始 ETA", "最新 ETA", "柜号"))
        e = engine(tracker=(tracker,))
        result = e.query_records(fields=["eta_original", "eta_latest", "ata"], filters=[
            {"field": "eta_latest", "op": "gte", "value": "2026-12-03T09:00:00+08:00"}])
        self.assertEqual(result["records"][0]["source_ref"]["row"], 2)
        self.assertEqual(result["records"][0]["source_ref"]["revision"], 4)
        self.assertEqual(result["records"][0]["eta_original"], "2026-12-02")
        self.assertEqual(result["records"][0]["ata"], "2026-12-04")
        self.assertIn({"field": "eta_latest", "column": 4, "header": "最新 ETA"}, result["field_lineage"]["eta"])
        self.assertEqual(e.query_records(filters=[{"field": "eta_latest", "op": "gte", "value": "2026-12-03"}])["data_status"],
                         "no_matches")

    def test_conflicts_are_not_confirmed_and_reconcile_returns_both_origins(self):
        ledger = source("ledger", "stock", [
            {"contract_number": "C1", "loading_number": "LOAD1", "sku": "0001", "ledger_container_number": BOX_A},
            {"contract_number": "C2", "sku": "0002"},
        ])
        tracker = source("tracker", "tracking", [
            {"contract_number": "C1", "loading_number": "LOAD1", "container_number": BOX_B},
            {"contract_number": "C2", "container_number": BOX_C},
        ])
        e = engine(ledger=(ledger,), tracker=(tracker,))
        self.assertEqual(e.aggregate_records(field="container_number")["values"], [BOX_C])
        self.assertEqual(e.aggregate_records(field="container_number")["disputed_container_count"], 2)
        reconciliation = e.reconcile_records(field="contract_number", value="C1")
        self.assertEqual(reconciliation["counts"], {"conflict": 1})
        issue = reconciliation["issues"][0]
        self.assertEqual((issue["ledger"]["source_id"], issue["tracker"]["source_id"]), ("stock", "tracking"))
        rows = e.query_records(scope="products", fields=["sku", "container_number"])["records"]
        self.assertEqual([r["container_number"] for r in rows], [None, None])  # no unverified SKU assignment

    def test_all_disputed_is_not_an_empty_column(self):
        a = source("ledger", "a", [{"contract_number": "C1", "loading_number": "X", "sku": "S",
                                     "ledger_container_number": BOX_A}])
        b = source("tracker", "b", [{"contract_number": "C1", "loading_number": "X", "container_number": BOX_B}])
        e = engine(ledger=(a,), tracker=(b,))
        self.assertEqual(e.aggregate_records(field="container_number")["data_status"], "ambiguous_relationship")
        self.assertEqual(e.query_records(fields=["container_number"])["data_status"], "ambiguous_relationship")

    def test_rollup_row_is_excluded_from_product_quantity_totals(self):
        a = source("ledger", "a", [{"sku": "1", "quantity": 3, "quantity_unit": "PCS"},
                                   {"sku": "2", "quantity": 5, "quantity_unit": "PCS"},
                                   {"product_name": "总计", "quantity": 8, "quantity_unit": "PCS"}])
        result = engine(ledger=(a,)).aggregate_records(metric="sum", field="quantity")
        self.assertEqual(result["quantity_by_unit"], {"PCS": "8"})
        self.assertEqual(result["excluded_rollup_rows"], 1)
        self.assertEqual(engine(ledger=(a,)).aggregate_records(scope="products", metric="count")["value"], 2)

    def test_safe_paging_and_input_shapes(self):
        base = source("ledger", "a", [{"sku": "0001"}] * 24)
        e = engine(ledger=(base,))
        first = e.query_records(fields=["sku"], limit=3)
        self.assertEqual((len(first["records"]), first["next_offset"], first["matched_rows"]), (3, 3, 24))
        with_offset = e.query_records(fields=["sku"], limit=3, offset=3)
        self.assertEqual(with_offset["records"][0]["source_ref"]["row"], 5)
        for data in (
            {"fields": {"value": "sku"}}, {"scope": {"x": 2}}, {"filters": [{"field": ["sku"], "op": "eq"}]},
            {"filters": [{"field": "sku", "op": ["eq"], "value": "0001"}]}, {"filters": "x"},
            {"filters": [{"field": "sku", "op": "eq", "value": []}]}, {"limit": True}, {"offset": -1},
            {"filters": [{"field": "computed_python", "op": "exec", "value": "anything"}]},
        ):
            self.assertEqual(e.query_records(**data)["data_status"], "invalid_arguments")
        self.assertEqual(e.aggregate_records(metric=["sum"])["data_status"], "invalid_arguments")
        self.assertEqual(e.aggregate_records(metric="sum", field="store")["data_status"], "invalid_arguments")


if __name__ == "__main__":
    unittest.main()
