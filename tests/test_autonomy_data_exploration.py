"""Public synthetic evidence for multilingual labels, distinct identity and discovery tool schemas."""

import json
import unittest

from data_query import QueryEngine
from query_protocol import SHIPMENT_SCOPE_TOOL, QueryProtocolError, native_query_schemas, parse_query_args
from source_business import BusinessSnapshot, SourceRows
from source_files import describe_sheet, normalize_sheet, parse_upload
from source_tools import WorkspaceTools


def _filter(field, op, value):
    return {"field": field, "op": op, "value": value}


def _sheet(data):
    return parse_upload("public-demo.csv", data.encode()).sheets[0]


def _source(kind, ident, rows, mapping=None):
    return SourceRows(kind="csv", file=f"{ident}.csv", sheet="CSV",
                      rows=[{"source_row": i, **row} for i, row in enumerate(rows, 2)],
                      source_id=ident, purpose=kind, mapping=mapping or {})


class AutonomousDataExplorationTests(unittest.TestCase):
    def test_optional_projection_and_safe_aliases_do_not_widen_the_query(self):
        parsed = parse_query_args("query_records", json.dumps({
            "filters": [{"field": "vessel", "value": "Sample Ferry"}],
        }))
        self.assertEqual(parsed, {"limit": 18, "filters": [
            {"field": "vessel_name", "op": "eq", "value": "Sample Ferry"}]})
        with self.assertRaises(QueryProtocolError):
            parse_query_args("query_records", '{"filters":[{"field":"not_a_column","value":"X"}]}')
        with self.assertRaises(QueryProtocolError):
            parse_query_args("query_records", '{"scope":"not_a_scope"}')

    def test_product_code_is_string_sku_and_separate_sku_wins(self):
        product = _sheet("Product Code,Product Name,Container Number\n00007,Lamp,ABCU1234567\n")
        self.assertEqual(describe_sheet(product)["suggested_purpose"], "ledger")
        inferred = normalize_sheet(product, "ledger")
        self.assertEqual(inferred.mapping["sku"], 0)
        self.assertEqual(inferred.records[0]["sku"], "00007")
        self.assertEqual(inferred.stats["unique_sku_count"], 1)

        two = _sheet("Product Code,SKU,Product Name,Container Number\nFAMILY-X,00008,Lamp,ABCU1234567\n")
        selected = normalize_sheet(two, "ledger")
        self.assertEqual(selected.mapping["sku"], 1)
        self.assertEqual(selected.records[0]["sku"], "00008")
        self.assertTrue(any(issue["code"] == "ambiguous_header" for issue in selected.issues))
        explicit_tracker = _sheet("Product Code,Container Number,ETA" + chr(10)
                                  + "Reference,ABCU1234567,2027-12-01" + chr(10))
        self.assertEqual(normalize_sheet(explicit_tracker, "tracker").records[0]["container_number"], "ABCU1234567")

    def test_discovery_transitions_to_exact_verified_box_ids_and_never_guess(self):
        warehouse = _source("ledger", "s1", [
            {"store_id": "E-1", "store": "Oak Town East", "sku": "00001", "ledger_container_number": "ABCU1234567"},
            {"store_id": "W-2", "store": "Oak Town West", "sku": "00002", "ledger_container_number": "DEFU1234567"},
        ])
        tracking = _source("tracker", "s2", [
            {"store_id": "E-1", "container_number": "ABCU1234567", "eta": "2027-12-22"},
            {"store_id": "W-2", "container_number": "DEFU1234567", "eta": "2027-12-23"},
        ])
        engine = QueryEngine(BusinessSnapshot(ledgers=[warehouse], trackers=[tracking]))
        store_candidates = engine.aggregate_records(field="container_number", metric="list_distinct",
                                                     filters=[_filter("store", "contains", "ＯＡＫ ＴＯＷＮ")], limit=1)
        self.assertEqual(store_candidates["value_count"], 2)
        result = store_candidates["text_discovery"][0]
        self.assertEqual(result["candidate_count"], 2)  # never inferred from a page of one
        self.assertTrue(result["ambiguous"])
        self.assertEqual({candidate["store_name"] for candidate in result["candidates"]},
                         {"Oak Town East", "Oak Town West"})

        # One actually verified ID/name pair carries store identity to the tracker
        # even though tracker has neither the text name nor product line data.
        only_east = engine.aggregate_records(scope="tracker", field="container_number",
                                            filters=[_filter("store", "contains", "town east")])
        self.assertEqual(only_east["values"], ["ABCU1234567"])
        self.assertFalse(only_east["text_discovery"][0]["ambiguous"])
        self.assertEqual(only_east["text_discovery"][0]["candidates"][0]["store_id"], "E-1")

        recorded = engine.query_records(scope="tracker", fields=["container_number", "eta"],
                                        filters=[_filter("container_number", "in", only_east["values"])])
        self.assertEqual(recorded["records"][0]["eta"], "2027-12-22")
        self.assertEqual(recorded["records"][0]["source_ref"]["source_id"], "s2")

    def test_text_search_is_literal_neither_regex_nor_partial_id_matching(self):
        shipment = _source("ledger", "s1", [
            {"sku": "00001", "product_name": "Small (Blue) Lamp", "store": "Oak Town",
             "ledger_container_number": "ABCU1234567"},
        ])
        engine = QueryEngine(BusinessSnapshot(ledgers=[shipment]))
        for field, term in (("container_number", "1234"), ("sku", "00"), ("store", "O"), ("eta", "27")):
            with self.subTest(field=field):
                args = {"fields": ["sku"], "filters": [_filter(field, "contains", term)]}
                with self.assertRaises(QueryProtocolError):
                    parse_query_args("query_records", json.dumps(args))
                self.assertEqual(engine.query_records(**args)["data_status"], "invalid_arguments")
        raw = json.dumps({"fields": ["sku"], "filters": [_filter("product_name", "contains", "(blue)")]})
        self.assertEqual(engine.query_records(**parse_query_args("query_records", raw))["records"][0]["sku"], "00001")
        self.assertEqual(engine.query_records(filters=[_filter("product_name", "contains", ".*")])["matched_rows"], 0)
        schema = native_query_schemas({"query_records"})[0]["function"]["parameters"]
        self.assertIn("contains", schema["properties"]["filters"]["items"]["properties"]["op"]["enum"])

    def test_compact_scope_tool_grounded_success_and_ambiguity(self):
        a = _source("ledger", "ledger-id", [
            {"sku": "0001", "store": "Harbor East", "ledger_container_number": "ABCU1234567"},
            {"sku": "0002", "store": "Harbor West", "ledger_container_number": "DEFU1234567"},
        ])
        b = _source("tracker", "tracker-id", [
            {"store_id": "E-1", "store": "Harbor East", "container_number": "ABCU1234567"},
            {"store_id": "W-1", "store": "Harbor West", "container_number": "DEFU1234567"},
        ])
        engine = QueryEngine(BusinessSnapshot(ledgers=[a], trackers=[b]))
        lookup = WorkspaceTools._lookup_shipment_scope
        params = {"field": "store", "value": "Harbor", "output": "container_numbers"}
        self.assertEqual(parse_query_args(SHIPMENT_SCOPE_TOOL, json.dumps(params)), params)
        ambiguous = lookup(engine, **params)
        self.assertEqual(ambiguous["data_status"], "ambiguous_relationship")
        self.assertEqual(ambiguous["values"], [])
        self.assertEqual(ambiguous["evidence_filters"], ())
        self.assertEqual(ambiguous["text_discovery"][0]["candidate_count"], 2)

        # ID resolution should not carry tracker snapshots or unrelated planned
        # dates into a current-carrier ETA question.
        default = parse_query_args(SHIPMENT_SCOPE_TOOL, '{"field":"store","value":"Harbor E"}')
        scoped = lookup(engine, **default)
        self.assertEqual(scoped["values"], ["ABCU1234567"])
        self.assertNotIn("records", scoped)
        with self.assertRaises(QueryProtocolError):
            parse_query_args(SHIPMENT_SCOPE_TOOL, json.dumps({**params, "output": "records"}))

        one = lookup(engine, field="store", value="Harbor E", output="container_numbers")
        self.assertEqual(one["canonical_operation"], "aggregate_records")
        self.assertEqual(one["values"], ["ABCU1234567"])
        self.assertEqual(one["evidence_filters"], [_filter("store", "eq", "Harbor East")])

        products = lookup(engine, field="store_name", value="Harbor E", output="products")
        self.assertEqual(products["canonical_operation"], "query_records")
        self.assertEqual(products["records"][0]["sku"], "0001")
        self.assertEqual(products["records"][0]["source_ref"]["source_id"], "ledger-id")
        with self.assertRaises(QueryProtocolError):
            parse_query_args(SHIPMENT_SCOPE_TOOL, json.dumps({**params, "field": "note"}))

        # A nonexact code remains no match, even if it is a prefix of a real SKU.
        no_guess = lookup(engine, field="sku", value="000", output="container_numbers")
        self.assertEqual(no_guess["data_status"], "no_matches")

    def test_reconciliation_can_find_disagreement_from_tracker_only_source_selection(self):
        a = _source("ledger", "ledger-id", [{"sku": "1", "contract_number": "C1", "loading_number": "L1",
                                              "ledger_container_number": "ABCU1234567"}])
        b = _source("tracker", "tracker-id", [{"contract_number": "C1", "loading_number": "L1",
                                               "container_number": "DEFU1234567"}])
        engine = QueryEngine(BusinessSnapshot(ledgers=[a], trackers=[b]))
        issue = engine.reconcile_records(field="contract_number", value="C1", source_ids=["tracker-id"])
        self.assertEqual(issue["issues_total"], 1)
        self.assertEqual(issue["issues"][0]["tracker"]["source_id"], "tracker-id")
        bogus = engine.reconcile_records(field="container_number", value="TX-NOT-A-CONTAINER")
        self.assertEqual(bogus["data_status"], "invalid_arguments")


if __name__ == "__main__":
    unittest.main()
