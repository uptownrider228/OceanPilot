"""OceanPilot's HTTP workspace routes, without live credentials or any Feishu writes."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from agent_tools import LogisticsToolSession
from backend_api import create_app
from backend_workspace import WorkspaceService
from feishu_client import FeishuError, SheetGrid
from llm_config import ModelConfigError
from safecube_client import SafecubeError, ShipmentResponse
from schedule_monitor import EtaHistory


EXPLICIT = "TEST1234567"
OUTSIDE = "ABCD0000001"
SANDBOX = "ZZZZ0000000"
NODATA = "ZZZZ0000002"


def disabled_model():
    raise ModelConfigError("test workspaces do not need a model")


def grid(headers, *rows):
    return SheetGrid("集装箱追踪", 3, list(enumerate([list(headers), *map(list, rows)], 1)))


class OceanPilotWorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict("os.environ", {}, clear=True))
        tmp = self.enterContext(TemporaryDirectory())
        self.history = EtaHistory(Path(tmp) / "eta-history.json")
        self.personal = Mock()
        self.shared = Mock(return_value=[])
        self.provider = Mock()
        self.scope = {
            "FEISHU_SPREADSHEET_TOKEN": "test-shared-token",
            "FEISHU_CONTAINER_SPREADSHEET_TOKEN": "test-shared-token",
            "FEISHU_CONTAINER_SHEET_NAME": "集装箱追踪",
            "SAFECUBE_API_KEY": "test-example-key",
        }
        self.personal.return_value.read_grid.return_value = grid(
            ["SKU ID", "集装箱号（手填）", "旧沙盒柜号（停用）", "目的门店", "运输状态", "最近查询结果"],
            ["", EXPLICIT.lower(), "ZZZZ3000007", "软木门店", "IN_TRANSIT", "Sandbox fixture"],
        )
        normal = Path(__file__).with_name("fixtures").joinpath(SANDBOX + ".json").read_text()
        self.provider.get_shipment.side_effect = lambda n: ShipmentResponse(
            n, json.loads(normal) if n == SANDBOX else {}, normal if n == SANDBOX else "{}",
            200, "2026-12-01T10:00:00+00:00", None if n == SANDBOX else "EMPTY_TRACKING_DATA",
        )

    def http(self, config=None, *, peer="127.0.0.1"):
        self.provider.__enter__ = Mock(return_value=self.provider)
        self.provider.__exit__ = Mock(return_value=None)
        app = create_app(registry_factory=disabled_model, workspace_factory=lambda: WorkspaceService(
            config=self.scope if config is None else config,
            personal_reader=self.personal, shared_reader=self.shared,
            mapping_loader=lambda: {EXPLICIT.lower(): SANDBOX, OUTSIDE.lower(): NODATA},
            history=self.history, safecube_factory=lambda: self.provider,
            tools_factory=lambda: LogisticsToolSession(safecube=self.provider, history=self.history,
                                                       reader=self.shared),
        ))
        return self.enterContext(TestClient(app, base_url="http://127.0.0.1:8000", client=(peer, 4170)))

    def test_configured_sources_are_not_claimed_connected_without_read(self):
        http = self.http()
        state = http.get("/api/workspace/sources").json()["sources"]
        self.assertEqual({x["id"]: x["status"] for x in state}, {
            "shared_ledger": "configured", "personal_tracker": "configured",
            "excel_upload": "not_available", "safecube": "configured",
        })
        self.assertTrue(all(x["checked_at"] is None for x in state))
        self.shared.assert_not_called()
        self.personal.assert_not_called()
        self.provider.get_shipment.assert_not_called()

    def test_source_checks_report_observed_success_and_provider_failure(self):
        http = self.http()
        self.shared.side_effect = FeishuError("private token and upstream message")
        state = http.post("/api/workspace/sources/check", json={}).json()["sources"]
        self.assertEqual({x["id"]: x["status"] for x in state}, {
            "shared_ledger": "error", "personal_tracker": "connected",
            "excel_upload": "not_available", "safecube": "connected",
        })
        self.assertNotIn("private token", repr(state))
        self.assertEqual(self.history.changes(SANDBOX)["observation_count"], 0)
        self.provider.get_shipment.assert_called_once_with(SANDBOX)

    def test_personal_scope_with_no_configuration_never_reads_shared(self):
        http = self.http(config={"FEISHU_SPREADSHEET_TOKEN": "test-shared-token"})
        self.assertEqual(http.get("/api/workspace/shipments").json()["status"], "not_connected")
        monitor = http.get("/api/workspace/monitoring").json()
        self.assertEqual((monitor["targets"], monitor["monitor_running"]), ([], False))
        result = http.post("/api/workspace/tracking", json={"container_number": EXPLICIT, "scope": "personal"})
        self.assertEqual(result.json()["error"]["code"], "personal_tracker_unavailable")
        self.personal.assert_not_called()
        self.shared.assert_not_called()
        self.provider.get_shipment.assert_not_called()

    def test_personal_binding_to_shared_by_sku_tab_is_rejected(self):
        http = self.http(config={**self.scope, "FEISHU_CONTAINER_SHEET_NAME": "模拟出口台账"})
        view = http.get("/api/workspace/shipments").json()
        self.assertEqual((view["status"], view["shipments"]), ("error", []))
        self.personal.assert_not_called()
        self.shared.assert_not_called()

    def test_tracker_only_contains_rows_after_header_and_ignores_legacy_mapping(self):
        http = self.http()
        result = http.get("/api/workspace/shipments").json()
        row = result["shipments"][0]
        self.assertEqual((row["container_number"], row["store"], row["sandbox_query_number"]),
                         (EXPLICIT, "软木门店", SANDBOX))
        self.assertEqual(row["transport_data_environment"], "sandbox")
        self.personal.assert_called_once_with("test-shared-token", "集装箱追踪")
        self.assertNotIn("ZZZZ3000007", repr(result))
        self.shared.assert_not_called()
        self.provider.get_shipment.assert_not_called()

    def test_official_dynamic_sandbox_numbers_are_valid_in_personal_tracker(self):
        http = self.http()
        self.personal.return_value.read_grid.return_value = grid(["集装箱号（手填）"], ["ZZZZ100000"], [EXPLICIT])
        response = http.get("/api/workspace/shipments")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual([row["container_number"] for row in response.json()["shipments"]],
                         ["ZZZZ100000", EXPLICIT])
        self.provider.get_shipment.assert_not_called()

    def test_wrong_sheet_shape_and_duplicate_numbers_fail_closed(self):
        http = self.http()
        self.personal.return_value.read_grid.return_value = grid(["SKU", "集装箱号"], ["SKU-1", EXPLICIT])
        self.assertEqual(http.get("/api/workspace/shipments").json()["status"], "error")
        self.personal.return_value.read_grid.return_value = grid(["集装箱号"], [EXPLICIT], [EXPLICIT.lower()], ["garbage"])
        result = http.get("/api/workspace/shipments").json()
        self.assertEqual((result["status"], result["shipments"]), ("connected", []))
        self.assertIn("Excluded 2", result["detail"])

    def test_outside_personal_denied_even_if_number_has_shared_sandbox_mapping(self):
        http = self.http()
        response = http.post("/api/workspace/tracking", json={"container_number": OUTSIDE, "scope": "personal"})
        self.assertEqual(response.status_code, 404)
        self.provider.get_shipment.assert_not_called()

    def test_workspace_tracking_reuses_typed_geometry_and_keeps_number_distinctions(self):
        http = self.http()
        response = http.post("/api/workspace/tracking", json={"container_number": EXPLICIT, "scope": "personal"})
        self.assertEqual(response.status_code, 200, response.text)
        view = response.json()
        self.assertEqual(view["safecube_requests"], 1)
        kinds = {x["type"]: x for x in view["blocks"]}
        self.assertEqual(set(kinds), {"container", "timeline", "ais"})
        ais = kinds["ais"]
        self.assertEqual((ais["requested_number"], ais["sandbox_query_number"]), (EXPLICIT, SANDBOX))
        self.assertTrue(ais["provenance"]["simulated"])
        self.assertNotEqual(ais["ais_position"]["latitude"], ais["container_position"]["latitude"])
        self.assertGreater(len(ais["route_segments"][0]["path"]), 0)
        self.provider.get_shipment.assert_called_once_with(SANDBOX)
        self.shared.assert_not_called()

    def test_monitor_refresh_records_once_and_browsing_history_has_no_request(self):
        http = self.http()
        before = http.get("/api/workspace/monitoring").json()
        self.assertEqual(before["targets"][0]["history"]["data_status"], "no_history")
        self.assertFalse(before["monitor_running"])
        response = http.post("/api/workspace/monitoring/refresh", json={"container_number": EXPLICIT, "scope": "personal"})
        self.assertEqual(response.status_code, 200, response.text)
        history = next(b for b in response.json()["blocks"] if b["type"] == "eta_history")
        self.assertEqual((history["observation_count"], history["query_mode"], history["comparison"]["status"]),
                         (1, "live_comparison", "insufficient_history"))
        after = http.get("/api/workspace/monitoring").json()["targets"][0]
        self.assertEqual((after["history"]["observation_count"], after["history"]["query_mode"]), (1, "local_history"))
        self.provider.get_shipment.assert_called_once_with(SANDBOX)

    def test_sandbox_scope_is_explicit_and_no_data_is_not_an_error(self):
        http = self.http(config={})
        response = http.post("/api/workspace/tracking", json={"container_number": NODATA.lower(), "scope": "sandbox"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "no_data")
        self.personal.assert_not_called()
        invalid = http.post("/api/workspace/tracking", json={"container_number": OUTSIDE, "scope": "sandbox"})
        self.assertEqual(invalid.status_code, 422)
        self.provider.get_shipment.assert_called_once_with(NODATA)
        selected = http.get("/api/workspace/monitoring", params={"sandbox_number": NODATA}).json()
        self.assertEqual(selected["targets"][0]["history"]["latest"]["data_status"], "no_data")

    def test_upstream_error_is_clean_and_history_records_failed_fetch(self):
        http = self.http()
        self.provider.get_shipment.side_effect = SafecubeError("timeout", "private upstream error with credential")
        response = http.post("/api/workspace/monitoring/refresh", json={"container_number": SANDBOX, "scope": "sandbox"})
        self.assertEqual(response.status_code, 504)
        self.assertNotIn("private upstream", response.text)
        stored = http.get("/api/workspace/monitoring", params={"sandbox_number": SANDBOX}).json()
        self.assertEqual(stored["targets"][0]["history"]["latest"]["data_status"], "error")
        self.assertEqual(stored["targets"][0]["history"]["latest"]["eta"], None)

    def test_same_origin_and_json_body_restrictions_cover_workspace_posts(self):
        http = self.http()
        endpoint = "/api/workspace/tracking"
        response = http.post(endpoint, json={"container_number": SANDBOX, "scope": "sandbox"},
                             headers={"Origin": "https://external.invalid"})
        self.assertEqual(response.status_code, 403)
        plain = http.post(endpoint, content="password")
        self.assertEqual(plain.status_code, 415)
        extra = http.post(endpoint, json={"container_number": SANDBOX, "scope": "sandbox", "key": "private"})
        self.assertEqual(extra.status_code, 422)
        self.assertNotIn("private", extra.text)
        self.provider.get_shipment.assert_not_called()
