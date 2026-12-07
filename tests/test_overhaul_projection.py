"""Projection regression tests; synthetic rows and simulated tracking, no network."""

from dataclasses import replace
import unittest

from agent_evidence import ViewSelection
from agent_loop import GroundedObservation
from source_tools import WorkspaceTools
from test_backend_payloads import as_json, lookup_observation, view
from test_core_data_query import BOX_A, BOX_B, engine, source


def observed(tool, result, *, evidence_id="r1", arguments=None, metadata=None):
    return GroundedObservation(tool, arguments or {}, result, metadata or {}, evidence_id)


def render(*observations, views=()):
    return as_json(view(*observations, presentation=views))


class ValidatedProjectionTests(unittest.TestCase):
    def test_text_only_and_wrong_evidence_id_never_render_legacy_cards(self):
        obs = replace(lookup_observation(), evidence_id="r1")
        self.assertEqual([b["type"] for b in render(obs)], ["text"])
        self.assertEqual([b["type"] for b in render(obs, views=(ViewSelection("r99", ("products",)),))], ["text"])
        self.assertEqual([b["type"] for b in render(obs, views=(ViewSelection("r1", ("products",)),))],
                         ["text", "products"])

    def test_select_map_or_timeline_without_unapproved_cards_or_other_evidence(self):
        selected = observed("track_container", {
            "data_status": "ok", "simulated": True,
            "events": [{"description": "Fixture loaded"}],
            "ais_status": "OK", "ais_position": {"latitude": 25.5, "longitude": -50.1, "source": "safecube_ais"},
        }, arguments={"container_number": BOX_A})
        unrelated = replace(selected, evidence_id="r2", arguments={"container_number": BOX_B})
        map_ = render(unrelated, selected, views=(ViewSelection("r1", ("ais",)),))
        self.assertEqual([b["type"] for b in map_], ["text", "ais"])
        self.assertEqual(map_[1]["requested_number"], BOX_A)
        self.assertEqual(map_[1]["ais_position"]["longitude"], -50.1)
        self.assertTrue(map_[1]["provenance"]["simulated"])
        timeline = render(selected, views=(ViewSelection("r1", ("timeline",)),))
        self.assertEqual([b["type"] for b in timeline], ["text", "timeline"])

    def test_canonical_product_projection_includes_actual_store_and_contract_not_model_guesses(self):
        sku = source("ledger", "sample-good", [
            {"sku": "00070", "product_name": "Fixture Shelf", "quantity": 0, "quantity_unit": "CTN",
             "store": "Actual Harbour", "contract_number": "ACTUAL-91", "invoice_number": "INVOICE-OTHER"},
            {"sku": "00071", "product_name": "Fixture Tray", "quantity": 7, "quantity_unit": "PCS"},
        ])
        current = engine(ledger=(sku,)).query_records(fields=["sku", "product_name", "quantity"], scope="products")
        self.assertTrue(current["has_product_view"])
        model_data = WorkspaceTools.result_for_model("query_records", current)
        self.assertNotIn("product_view_rows", model_data)
        self.assertNotIn("contract_number", model_data["records"][0])
        evidence = observed("query_records", current)
        blocks = render(evidence, views=(ViewSelection("r1", ("products",)),))
        self.assertEqual([b["type"] for b in blocks], ["text", "products"])
        table = blocks[1]
        self.assertEqual(table["rows"][0]["store"], "Actual Harbour")
        self.assertEqual(table["rows"][0]["contract_number"], "ACTUAL-91")
        self.assertEqual(table["rows"][0]["invoice_number"], "INVOICE-OTHER")
        self.assertEqual(table["rows"][0]["quantity"], 0)
        self.assertEqual(table["rows"][0]["sku"], "00070")
        self.assertIsNone(table["rows"][1]["store"])
        self.assertNotIn("ledger_container_number", table["columns"])
        self.assertEqual(table["source_references"][0],
                         {"file": "sample-good.xlsx", "sheet": "sample-good-sheet", "row": 2})

    def test_explicit_product_columns_do_not_expand_to_unrequested_cargo_facts(self):
        sku = source("ledger", "demo", [{"sku": "0009", "product_name": "Rail", "quantity": 9,
                                          "contract_number": "Unrequested", "store": "Sample"}])
        args = {"fields": ["sku", "product_name"], "scope": "products"}
        obs = observed("query_records", engine(ledger=(sku,)).query_records(**args), arguments=args)
        _, table = render(obs, views=(ViewSelection("r1", ("products",)),))
        self.assertEqual(table["columns"], ["sku", "product_name"])
        self.assertIsNone(table["rows"][0]["quantity"])

    def test_canonical_records_use_requested_fields_and_only_safe_refs(self):
        obs = observed("query_records", {"data_status": "ok", "projection": ["vessel_name", "container_number", "hidden"],
            "records": [{"vessel_name": "Fixture Starling", "container_number": BOX_A, "hidden": "not shown",
                         "source_ref": {"file": "/private/work/fixture.csv", "sheet": "Sheet A", "row": 5,
                                        "path": "/private/work/fixture.csv", "token": "hidden"}}]})
        _, table = render(obs, views=(ViewSelection("r1", ("records",)),))
        self.assertEqual(table["columns"], ["vessel_name", "container_number"])
        self.assertEqual(table["rows"][0], {"values": ["Fixture Starling", BOX_A],
            "source_reference": {"file": "fixture.csv", "sheet": "Sheet A", "row": 5}})

    def test_conflict_keeps_both_values_and_origins_without_picking_a_winner(self):
        obs = observed("reconcile_records", {"data_status": "ok", "issues_total": 1, "issues": [{
            "status": "conflict", "field": "container_number", "ledger_value": BOX_A, "tracker_value": BOX_B,
            "ledger": {"file": "goods.xlsx", "sheet": "Order", "row": 2},
            "tracker": {"file": "tracker.csv", "sheet": "Boxes", "row": 4},
        }]})
        self.assertEqual(len(render(obs)), 1)
        _, table = render(obs, views=(ViewSelection("r1", ("conflicts",)),))
        row, = table["rows"]
        self.assertEqual((row["ledger_value"], row["tracker_value"]), (BOX_A, BOX_B))
        self.assertEqual((row["ledger"]["row"], row["tracker"]["row"]), (2, 4))
