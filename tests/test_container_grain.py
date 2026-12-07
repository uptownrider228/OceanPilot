"""Container manifests use entity pages. Product manifests still use source rows."""
import json
import unittest

from agent_evidence import EvidenceCatalog, ViewSelection
from agent_response import model_receipt
from query_protocol import parse_query_args
from test_core_data_query import BOX_A, BOX_B, engine, source
from test_overhaul_projection import observed, render


class ContainerGrainTests(unittest.TestCase):
    def setUp(self):
        self.ledger = source("ledger", "goods", [
            {"sku": f"{i:04d}", "ledger_container_number": BOX_A if i < 85 else BOX_B,
             "pol": "Shanghai", "store": "Test store", "ledger_original_eta": "2026-11-01"}
            for i in range(170)])
        self.tracker = source("tracker", "tracking", [
            {"container_number": BOX_A, "pod": "Boston", "transport_status": "At sea",
             "latest_eta": "2026-12-15", "data_updated_at": "2026-12-04T09:30:00Z"},
            {"container_number": BOX_A, "pod": "New York", "transport_status": "At sea",
             "latest_eta": "2026-12-16", "data_updated_at": "2026-12-05T09:30:00Z"}])
        self.e = engine(ledger=(self.ledger,), tracker=(self.tracker,))

    def test_two_entity_rows_and_traceable_field_conflict_through_api_block(self):
        args = parse_query_args("query_records", '{"scope":"containers"}')
        d = self.e.query_records(**args)
        self.assertEqual(d["matched_rows"], 2)
        self.assertIsNone(d["next_offset"])
        catalog = EvidenceCatalog()
        receipt = catalog.add("query_records", args, d)
        self.assertEqual(receipt["supports_views"], ["records"])
        note = model_receipt(receipt)
        self.assertNotIn("goods.xlsx", json.dumps(note))
        self.assertIn("Boston", str(note["values"]))
        _, block = render(observed("query_records", d, arguments=args), views=(ViewSelection("r1", ("records",)),))
        self.assertEqual(block["grain"], "container")
        self.assertEqual(block["matched_rows"], 2)
        self.assertEqual(block["rows"][0]["values"], [BOX_A, "Shanghai", None, "At sea", None, "2026-12-05T09:30:00Z"])
        self.assertEqual(block["rows"][1]["values"], [BOX_B, "Shanghai", None, None, None, None])
        meta = block["container_evidence"][BOX_A]
        self.assertEqual(meta["conflicts"], {"port_of_discharge": ["Boston", "New York"],
                                              "eta_latest": ["2026-12-15", "2026-12-16"]})
        self.assertEqual({(r["file"],r["rows"]) for r in meta["origins"]},
                         {("goods.xlsx","2–86"),("tracking.xlsx","2–3")})

    def test_group_before_paging_and_keep_all_selected_box_witnesses(self):
        args = {"filters": [{"field": "store", "op": "eq", "value": "Test store"}],
                "fields": ["container_number", "port_of_discharge"], "limit": 1}
        page = self.e.query_records(**args)
        self.assertEqual((page["matched_rows"], page["next_offset"]), (2,1))
        self.assertEqual(page["records"][0]["conflicts"]["port_of_discharge"], ["Boston","New York"])
        second = self.e.query_records(offset=1, **args)
        self.assertEqual(second["records"][0]["container_number"], BOX_B)
        self.assertIsNone(second["next_offset"])
        isolated = self.e.query_records(source_ids=["goods"], **args)
        self.assertEqual(isolated["records"][0]["conflicts"], {})
        self.assertIsNone(isolated["records"][0]["port_of_discharge"])

    def test_count_uses_selected_entity_including_within_groups(self):
        d = self.e.aggregate_records(scope="containers", metric="count", group_by=["store"])
        self.assertEqual((d["value"], d["matched_rows"], d["groups"][0]["value"]), (2,2,2))
        self.assertEqual(self.e.aggregate_records(scope="products", metric="count")["value"],170)

    def test_detail_queries_stay_at_sku_grain(self):
        rows = self.e.query_records(scope="products", fields=["container_number","sku"],
                                   filters=[{"field":"container_number","op":"eq","value":BOX_A}])
        self.assertEqual(rows["matched_rows"],85)
        self.assertTrue(rows["has_product_view"])
        self.assertEqual(len({r["sku"] for r in rows["records"]}),20)
        self.assertEqual(rows["records"][0]["sku"],"0000")
        _, block = render(observed("query_records", rows), views=(ViewSelection("r1", ("products",)),))
        self.assertEqual((block["type"], block["matched_rows"]), ("products",85))
        self.assertGreater(len(block["rows"]),1)

    def test_same_eta_in_two_timezones_is_not_a_conflict(self):
        src = source("tracker","timestamps",[
            {"container_number": BOX_A, "latest_eta": "2026-12-12T00:30:00Z", "pol": "SHANGHAI"},
            {"container_number": BOX_A, "latest_eta": "2026-12-12T08:30:00+08:00", "pol": "Shanghai"}])
        row, = engine(tracker=(src,)).query_records(scope="containers")["records"]
        self.assertEqual(row["conflicts"], {})
        self.assertIsNotNone(row["eta_latest"])


    def test_different_voyages_do_not_form_a_composite_shipment(self):
        tracks = source("tracker","only",[
            {"container_number":BOX_A,"voyage_number":"V1","pol":"Old origin"},
            {"container_number":BOX_A,"voyage_number":"V2","pod":"New destination"},
            {"container_number":"INTERNAL-01","pol":"Ignore"}])
        d = engine(tracker=(tracks,)).query_records(scope="containers")
        one, = d["records"]
        self.assertEqual(one["ambiguous_voyages"],["V1","V2"])
        self.assertIsNone(one["port_of_loading"])
        self.assertIsNone(one["port_of_discharge"])
