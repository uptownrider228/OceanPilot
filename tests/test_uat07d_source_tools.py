"""Independent source/capability/transport tests using a public Sandbox fixture and synthetic rows."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from agent_tools import (
    INVENTORY_ITEMS_TOOL, INVENTORY_TOOL, SOURCE_STATUS_TOOL, TRACK_INVENTORY_TOOL, WORKSPACE_TOOL_NAMES,
    LogisticsToolSession, tool_schemas, validate_tool_call,
)
from internal_logistics import LedgerUnavailable
from safecube_client import ShipmentResponse
from schedule_monitor import EtaHistory
from source_business import BusinessSnapshot, SourceRows
from source_tools import WorkspaceTools


TEST_BOX = "ZZZZ0000000"
BUSINESS_BOX = "ZZZZ9000001"  # format-valid synthetic ID; not in Safecube's public test allowlist


def _rows(kind, rows):
    return SourceRows(kind, "PRIVATE.xlsx", "Internal Tab", [
        {"source_row": i, **row} for i, row in enumerate(rows, 2)
    ])


def _ledger():
    return _rows("xlsx", [
        {"sku": "0001", "product_name": "Widget", "ledger_container_number": TEST_BOX,
         "contract_number": "SYN-C1", "store": "Shop A", "vessel": "Vessel Foo", "voyage_number": "A1"},
        {"sku": "0002", "product_name": "Loose goods", "ledger_container_number": None},
        {"sku": "0003", "product_name": "Not official", "ledger_container_number": BUSINESS_BOX,
         "ledger_latest_eta": "2027-03-04"},
    ])


def _tracker():
    return _rows("csv", [
        {"container_number": TEST_BOX, "vessel": "VESSEL FOO", "voyage_number": "A1",
         "eta": "2027-01-03", "transport_status": "In transit"},
        {"container_number": TEST_BOX, "vessel": "VESSEL FOO", "voyage_number": "A1",
         "eta": "2027-01-03", "transport_status": "In transit"},
        {"container_number": BUSINESS_BOX, "vessel": "Ship AB", "voyage_number": "AB1"},
    ])


class WorkspaceSourceToolsTests(unittest.TestCase):
    def session(self, *, ledger=None, tracker=None, metadata=(), reader_error=None, upstream=None):
        tmp = self.enterContext(TemporaryDirectory())
        self.reader = Mock(return_value=BusinessSnapshot(ledger, tracker), side_effect=reader_error)
        self.metadata = Mock(return_value=list(metadata))
        return WorkspaceTools(self.reader, history=EtaHistory(Path(tmp) / "eta.json"),
                              safecube=upstream, source_metadata=self.metadata)

    def test_dynamic_schemas_cannot_be_called_by_legacy_session(self):
        defaults = {tool["function"]["name"] for tool in tool_schemas()}
        self.assertEqual(len(defaults), 12)
        self.assertFalse(defaults & WORKSPACE_TOOL_NAMES)
        registered = tool_schemas(allowed_names=WORKSPACE_TOOL_NAMES)
        self.assertEqual({tool["function"]["name"] for tool in registered}, WORKSPACE_TOOL_NAMES)
        for tool in registered:
            name = tool["function"]["name"]
            self.assertEqual(validate_tool_call(name, "{}"), (None, None))
            self.assertEqual(validate_tool_call(name, '{"value":"injected"}')[1], "invalid_arguments")
            self.assertEqual(LogisticsToolSession().execute(name)["data_status"], "unknown_tool")

    def test_only_tracker_allows_inventory_vessels_eta_status_not_products(self):
        mock = Mock()
        tools = self.session(tracker=_tracker(), upstream=mock, metadata=(
            {"purpose": "tracker", "kind": "csv", "fields": ["container_number", "vessel", "eta", "malicious field"]},
        ))
        sources = tools.execute(SOURCE_STATUS_TOOL)
        self.assertEqual(sources["workspace_status"], "available")
        self.assertEqual(sources["sources"], [{
            "purpose": "tracker", "kind": "csv", "status": "available",
            "fields": ["container_number", "eta", "transport_status", "vessel", "voyage_number"],
            "mapped_fields": ["container_number", "eta", "vessel"], "record_count": 3,
        }])
        self.assertNotIn("PRIVATE.xlsx", json.dumps(sources))
        self.assertNotIn("VESSEL FOO", json.dumps(sources))
        self.assertTrue(sources["capabilities"]["stored_eta"])
        self.assertTrue(sources["capabilities"]["stored_status"])
        self.assertFalse(sources["capabilities"]["items"])
        self.assertNotIn("query_by_sku", tools.available_tool_names())
        self.assertIn("track_container", tools.available_tool_names())
        self.assertIn("query_by_container", tools.available_tool_names())
        local = tools.execute(INVENTORY_TOOL)
        self.assertEqual(local["unique_container_count"], 2)
        self.assertEqual(local["containers"], [TEST_BOX, BUSINESS_BOX])
        self.assertEqual(local["vessel_count"], 2)
        self.assertEqual(local["saved_transport"][0]["eta"], "2027-01-03")
        self.assertEqual(local["saved_transport"][0]["transport_status"], "In transit")
        self.assertEqual(tools.execute(INVENTORY_ITEMS_TOOL)["data_status"], "items_source_unavailable")
        self.reader.assert_called_once_with()
        self.metadata.assert_called_once_with()
        mock.get_shipment.assert_not_called()

    def test_only_ledger_includes_allocated_products_and_flags_unassigned(self):
        mock = Mock()
        tools = self.session(ledger=_ledger(), upstream=mock)
        self.assertTrue(tools.capabilities()["capabilities"]["sku"])
        self.assertIn("query_by_sku", tools.available_tool_names())
        self.assertIn("query_by_store", tools.available_tool_names())
        self.assertIn("query_by_contract", tools.available_tool_names())
        self.assertEqual(tools.execute(INVENTORY_TOOL)["unique_container_count"], 2)
        result = tools.execute(INVENTORY_ITEMS_TOOL)
        self.assertEqual([row["sku"] for row in result["items"]], ["0001", "0003"])
        self.assertEqual(result["containers"], [TEST_BOX, BUSINESS_BOX])
        self.assertEqual(result["items_unassigned_count"], 1)
        self.assertEqual(result["matched_item_rows"], 2)
        eta = tools.execute("get_eta", BUSINESS_BOX)
        self.assertEqual(eta["saved_transport"][0]["eta"], "2027-03-04")
        self.assertFalse(eta["simulated"])
        mock.get_shipment.assert_not_called()

    def test_both_sources_dedup_and_fetch_only_allowlisted_sandbox_once(self):
        raw = Path(__file__).with_name("fixtures").joinpath(TEST_BOX + ".json").read_text()
        external = Mock()
        external.get_shipment.return_value = ShipmentResponse(TEST_BOX, json.loads(raw), raw, 200,
                                                               "2026-12-01T10:00:00+00:00", None)
        tools = self.session(ledger=_ledger(), tracker=_tracker(), upstream=external)
        inventory = tools.execute(INVENTORY_TOOL)
        self.assertEqual((inventory["unique_container_count"], inventory["vessel_count"]), (2, 2))
        self.assertEqual(inventory["vessels"][0]["voyage_numbers"], ["A1"])
        external.get_shipment.assert_not_called()
        tracked = tools.execute(TRACK_INVENTORY_TOOL)
        self.assertEqual(tracked["data_status"], "partial")
        self.assertTrue(tracked["simulated"])
        self.assertEqual([row["data_status"] for row in tracked["shipments"]], ["ok", "unmapped"])
        self.assertIsNotNone(tracked["shipments"][0]["tracking"]["container_position"])
        self.assertIsNotNone(tools.response_metadata(TRACK_INVENTORY_TOOL, tracked)["shipments"][TEST_BOX]["ais_position"])
        tools.execute("get_eta", TEST_BOX)
        external.get_shipment.assert_called_once_with(TEST_BOX)
        self.assertEqual(tools.stats().safecube_requests, 1)

    def test_empty_and_unavailable_sources_are_not_successfully_inferred(self):
        external = Mock()
        tools = self.session(upstream=external)
        self.assertEqual(tools.execute(SOURCE_STATUS_TOOL)["workspace_status"], "not_connected")
        self.assertEqual(tools.execute(SOURCE_STATUS_TOOL)["sources"], [])
        for name in (INVENTORY_TOOL, TRACK_INVENTORY_TOOL, INVENTORY_ITEMS_TOOL):
            self.assertEqual(tools.execute(name)["data_status"], "source_required")
        external.get_shipment.assert_not_called()

        missing = self.session(metadata=({"purpose": "tracker", "kind": "csv", "fields": ["container_number"]},),
                               reader_error=LedgerUnavailable("source_unavailable"))
        actual = missing.execute(SOURCE_STATUS_TOOL)
        self.assertEqual(actual["workspace_status"], "source_unavailable")
        self.assertEqual(actual["sources"][0]["status"], "unavailable")
        self.assertEqual(actual["sources"][0]["fields"], [])
        self.assertIsNone(actual["sources"][0]["record_count"])

    def test_one_unreadable_source_does_not_silently_look_like_complete_inventory(self):
        tools = self.session(tracker=_tracker(), metadata=(
            {"purpose": "ledger", "kind": "xlsx", "fields": ["sku"]},
            {"purpose": "tracker", "kind": "csv", "fields": ["container_number"]},
        ))
        self.assertEqual(tools.execute(SOURCE_STATUS_TOOL)["workspace_status"], "partial")
        self.assertEqual(tools.execute(SOURCE_STATUS_TOOL)["sources"][0]["status"], "unavailable")
        snapshot = tools.execute(INVENTORY_TOOL)
        self.assertEqual(snapshot["workspace_status"], "partial")
        self.assertEqual(snapshot["unique_container_count"], 2)
        self.assertFalse(snapshot["items_source_available"])

    def test_conflict_and_ambiguous_voyage_not_sent_to_sandbox_or_assigned_products(self):
        external = Mock()
        tracker = _rows("csv", [
            {"container_number": BUSINESS_BOX, "contract_number": "SYN-C1", "loading_number": "SYN-L1"},
            {"container_number": "ZZZZ1000001", "voyage_number": "V1"},
            {"container_number": "ZZZZ1000001", "voyage_number": "V2"},
        ])
        ledger = _rows("xlsx", [
            {"ledger_container_number": TEST_BOX, "contract_number": "SYN-C1", "loading_number": "SYN-L1", "sku": "0004"},
        ])
        tools = self.session(ledger=ledger, tracker=tracker, upstream=external)
        result = tools.execute(TRACK_INVENTORY_TOOL)
        self.assertEqual({row["data_status"] for row in result["shipments"]}, {"link_conflict", "ambiguous_voyage"})
        self.assertEqual(tools.execute(INVENTORY_ITEMS_TOOL)["matched_item_rows"], 0)
        self.assertEqual(tools.execute(INVENTORY_ITEMS_TOOL)["items_unassigned_count"], 1)
        external.get_shipment.assert_not_called()


if __name__ == "__main__":
    unittest.main()
