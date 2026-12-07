"""Exercise the real FastAPI upload/validation/storage pipeline with no external services."""

from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote
from unittest import TestCase
from unittest.mock import Mock

from fastapi.testclient import TestClient

from backend_api import create_app
from llm_config import ModelConfigError
from safecube_client import ShipmentResponse
from schedule_monitor import EtaHistory
from source_catalog import SourceCatalog
from source_tools import WorkspaceTools


API = "/api/data-sources"
LEDGER = """Contract No.,Invoice No.,Loading No.,SKU,Product Name,Quantity,Unit,Destination Store,Container No.
C-1,I-1,LOAD-1,0007,Widget,2,CTN,East,ZZZZ0000000
C-1,I-1,LOAD-2,0007,Widget,3,PCS,West,
C-2,I-2,LOAD-3,0009,Bracket,4,CTN,West,ZZZZ0000000
C-3,I-3,LOAD-4,0009,Bracket,5,CTN,East,ZZZZ1000001
""".encode()
TRACKER = """合同号,发票号,装柜编号,柜号,船名,航次,预计到港时间,目的门店
C-1,I-1,LOAD-1,ZZZZ0000000,Test Ship,01,2026-12-21,East
C-1,I-1,LOAD-2,ZZZZ1000002,Second Test,02,2026-12-23,West
C-2,I-2,LOAD-3,,Test Ship,01,2026-12-21,West
C-3,I-3,LOAD-4,ZZZZ1000004,Third Test,03,2026-12-25,East
""".encode()
NO_BOX_LEDGER = b"Contract No.,SKU,Product Name,Quantity,Unit,Destination Store\nX,0003,Empty Box,3,PCS,A\n"


def _offline_registry():
    raise ModelConfigError("no provider in fixture")


class LocalSourcesHTTPTests(TestCase):
    def setUp(self):
        temp = self.enterContext(TemporaryDirectory())
        self.catalog = SourceCatalog(temp, feishu_enabled=False)
        self.app = create_app(registry_factory=_offline_registry, source_catalog_factory=lambda: self.catalog,
                              feishu_enabled=False)
        self.http = self.enterContext(self.client())

    def client(self):
        return TestClient(self.app, base_url="http://127.0.0.1:8001", client=("127.0.0.1", 54101))

    def checked(self, response, status=200):
        self.assertEqual(response.status_code, status, response.text[:1000])
        return response.json()

    def upload(self, name, raw, client=None):
        client = self.http if client is None else client
        return self.checked(client.post(API + "/upload", content=raw, headers={
            "Content-Type": "application/octet-stream", "X-Filename": quote(name),
        }))

    def selection(self, draft, purpose, sheet=None):
        sheet_id = next(x["id"] for x in draft["sheets"] if sheet is None or x["name"] == sheet)
        return {"draft_id": draft["draft_id"], "sheet_id": sheet_id, "purpose": purpose}

    def connect(self, draft, purpose, sheet=None):
        selection = self.selection(draft, purpose, sheet)
        preview = self.checked(self.http.post(API + "/preview", json=selection))
        self.assertTrue(preview["valid"], preview["issues"])
        selected = {**selection, "mapping": preview["mapping"]}
        return self.checked(self.http.post(API + "/connect", json=selected)), preview

    def catalog_state(self, client=None):
        client = self.http if client is None else client
        return self.checked(client.get(API))

    def shipments(self):
        result = self.checked(self.http.get("/api/workspace/shipments"))
        return {row["container_number"] for row in result["shipments"]}

    def test_sku_only_with_and_without_container_and_isolation(self):
        self.assertEqual(self.catalog_state()["sources"], [])
        self.assertEqual(self.shipments(), set())
        source, preview = self.connect(self.upload("source.csv", LEDGER), "ledger")
        self.assertEqual(preview["stats"]["ledger_row_count"], 4)
        self.assertEqual(preview["stats"]["unique_sku_count"], 2)
        self.assertEqual(preview["stats"]["missing_container_count"], 1)
        self.assertEqual(self.shipments(), {"ZZZZ0000000", "ZZZZ1000001"})
        self.assertIn("invoice_number", preview["mapping"])
        self.assertNotEqual(preview["mapping"]["invoice_number"], preview["mapping"]["contract_number"])
        self.assertEqual(preview["sample"][0][3], "0007")
        self.assertEqual(self.catalog_state()["sources"][0]["id"], source["id"])

        other = self.client()
        self.addCleanup(other.close)
        self.assertEqual(self.catalog_state(other)["sources"], [])
        response = other.get(f"{API}/{source['id']}/download?original=true")
        self.assertEqual(response.status_code, 404)

        invalid = self.selection(self.upload("not-business.csv", b"Unrelated column\nnot a source\n"), "ledger")
        self.assertEqual(self.http.post(API + "/connect", json=invalid).status_code, 422)
        self.assertEqual(self.catalog_state()["sources"][0]["id"], source["id"])
        replacement, preview = self.connect(self.upload("new-no-box.csv", NO_BOX_LEDGER), "ledger")
        self.assertEqual(preview["stats"]["missing_container_count"], 1)
        self.assertEqual(self.shipments(), set())
        self.assertNotEqual(replacement["id"], source["id"])
        self.assertEqual(self.http.get(f"{API}/{source['id']}/download?original=true").status_code, 404)
        self.assertEqual(self.http.delete(f"{API}/{replacement['id']}").status_code, 204)
        self.assertEqual(self.catalog_state()["sources"], [])
        self.assertEqual(self.shipments(), set())

    def test_tracker_only_then_dual_validation_and_original_export(self):
        tracker, preview = self.connect(self.upload("tracker.csv", TRACKER), "tracker")
        self.assertEqual(preview["stats"]["tracker_row_count"], 4)
        self.assertEqual(preview["stats"]["unique_container_count"], 3)
        self.assertEqual(self.shipments(), {"ZZZZ0000000", "ZZZZ1000002", "ZZZZ1000004"})
        catalog = self.catalog_state()
        self.assertEqual([r["purpose"] for r in catalog["sources"]], ["tracker"])
        ledger, _ = self.connect(self.upload("ledger.csv", LEDGER), "ledger")
        catalog = self.catalog_state()
        self.assertEqual({r["purpose"] for r in catalog["sources"]}, {"ledger", "tracker"})
        views = self.checked(self.http.get(API + "/views"))
        validation = catalog.get("validation") or views["validation"]
        issues = validation["issues"]
        self.assertTrue(any(r["status"] == "conflict" and r["ledger_value"] == "ZZZZ1000001"
                            and r["tracker_value"] == "ZZZZ1000004" for r in issues), issues)
        self.assertTrue(any(r["status"] in ("filled", "supplemented") and r["tracker_value"] == "ZZZZ1000002"
                            for r in issues), issues)
        for source, raw in ((tracker, TRACKER), (ledger, LEDGER)):
            response = self.http.get(f"{API}/{source['id']}/download?original=true")
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.content, raw)
        self.assertEqual(self.http.delete(f"{API}/{tracker['id']}").status_code, 204)
        self.assertEqual(self.shipments(), {"ZZZZ0000000", "ZZZZ1000001"})

    def tool_session(self, upstream):
        _, profile, _ = self.catalog.get(self.http.cookies.get("oceanpilot_local_profile"), create=False)
        return WorkspaceTools(lambda: profile.business_snapshot(profile.generation),
                              history=EtaHistory(profile.path / "fixture-eta.json"), safecube=upstream)

    def test_monitoring_requires_explicit_selection_and_preserves_visitor_isolation(self):
        ledger, _ = self.connect(self.upload("ledger.csv", LEDGER), "ledger")
        route = "/api/workspace/monitoring"
        initial = self.checked(self.http.get(route))
        self.assertEqual(initial["targets"], [])
        self.assertFalse(initial["monitor_running"])
        self.assertEqual(self.http.post(route + "/refresh", json={"scope": "personal",
            "container_number": "ZZZZ0000000"}).json()["error"]["code"], "container_not_monitored")
        self.assertEqual(self.http.put(route + "/targets", json={"container_numbers": ["ZZZZ3000007"]}).status_code, 422)
        self.assertEqual(self.http.put(route + "/targets", json={"container_numbers": ["ZZZZ0000000"]},
                                      headers={"Origin": "http://localhost:5173"}).status_code, 403)
        chosen = self.checked(self.http.put(route + "/targets", json={"container_numbers": ["ZZZZ0000000"]}))
        self.assertEqual(chosen["container_numbers"], ["ZZZZ0000000"])
        self.assertEqual([row["container_number"] for row in self.checked(self.http.get(route))["targets"]],
                         ["ZZZZ0000000"])
        other = self.client()
        self.addCleanup(other.close)
        self.assertEqual(self.checked(other.get(route))["targets"], [])
        self.assertEqual(self.http.delete(f"{API}/{ledger['id']}").status_code, 204)
        self.assertEqual(self.checked(self.http.get(route))["targets"], [])

    def test_missing_identifier_and_items_have_distinct_offline_tool_results(self):
        self.connect(self.upload("without-container.csv", NO_BOX_LEDGER), "ledger")
        unused = Mock(get_shipment=Mock(side_effect=AssertionError("No box is known")))
        tools = self.tool_session(unused)
        result = tools.execute("track_store_shipments", "A")
        self.assertEqual(result["data_status"], "no_tracking")
        self.assertEqual(result["matched_item_rows"], 1)
        self.assertEqual(result["items_without_container"], 1)
        self.assertEqual(result["shipments"], [])
        unused.get_shipment.assert_not_called()
        source = self.catalog_state()["sources"][0]
        self.assertEqual(self.http.delete(f"{API}/{source['id']}").status_code, 204)
        self.connect(self.upload("tracker.csv", TRACKER), "tracker")
        tools = self.tool_session(unused)
        result = tools.execute("query_by_container", "ZZZZ0000000")
        self.assertEqual(result["saved_transport"][0]["vessel"], "Test Ship")
        self.assertFalse(result["items_source_available"])
        self.assertEqual(tools.execute("query_by_sku", "0007")["data_status"], "items_source_unavailable")
        unused.get_shipment.assert_not_called()

    def test_contract_single_known_box_does_not_claim_sku_allocation(self):
        ledger = ("合同号,装柜编号,SKU,商品名称,数量,数量单位\n"
                  "C,LOAD-1,0001,Alpha,2,CTN\nC,LOAD-2,0002,Beta,1,PCS\n").encode()
        tracker = ("Contract No.,Container No.\nC,ZZZZ0000000\n").encode()
        self.connect(self.upload("items.csv", ledger), "ledger")
        self.connect(self.upload("tracking.csv", tracker), "tracker")
        raw = Path(__file__).with_name("fixtures").joinpath("ZZZZ0000000.json").read_text()
        external = Mock(get_shipment=Mock(return_value=ShipmentResponse(
            "ZZZZ0000000", json.loads(raw), raw, 200, "2026-12-01T10:00:00+00:00",
        )))
        tools = self.tool_session(external)
        result = tools.execute("track_contract_shipments", "C")
        self.assertEqual(result["containers"], ["ZZZZ0000000"])
        self.assertEqual(result["matched_item_rows"], 2)
        self.assertEqual(result["items_without_container"], 2)
        self.assertTrue(all(row["ledger_container_number"] is None for row in result["items"]))
        self.assertEqual({row["status"] for row in result["validation_issues"]}, {"ambiguous"})
        self.assertEqual(result["shipments"][0]["data_status"], "ok")
        self.assertEqual(result["shipments"][0]["tracking"]["source"], "Safecube Sandbox")
        self.assertEqual(tools.execute("get_eta", "ZZZZ0000000")["eta"], result["shipments"][0]["tracking"]["eta"])
        external.get_shipment.assert_called_once_with("ZZZZ0000000")

    def test_actual_xlsx_and_separate_tracker_if_fixture_supplied(self):
        raw_path = os.environ.get("OCEANPILOT_UAT_XLSX")
        if not raw_path:
            self.skipTest("set OCEANPILOT_UAT_XLSX to the supplied original workbook")
        path = Path(raw_path)
        raw = path.read_bytes()
        initial_hash = sha256(raw).digest()
        draft = self.upload(path.name, raw)
        self.assertEqual([s["name"] for s in draft["sheets"]],
                         ["模拟出口台账", "SKU来源核对", "说明与生成检查"])
        source, preview = self.connect(draft, "ledger", sheet="模拟出口台账")
        counts = preview["stats"]
        self.assertEqual(counts["ledger_row_count"], 168)
        self.assertEqual(counts["unique_sku_count"], 84)
        self.assertEqual(counts["store_count"], 2)
        self.assertEqual(counts["unique_container_count"], 0)
        self.assertEqual(counts["missing_container_count"], 168)
        self.assertEqual(counts["invalid_container_count"], 168)
        self.assertEqual(counts["source_container_label_count"], 4)
        self.assertEqual(counts["untyped_reference_count"], 2)
        self.assertNotIn("contract_number", preview["mapping"])
        self.assertNotIn("invoice_number", preview["mapping"])
        self.assertEqual(self.shipments(), set())

        # The workbook has no By Container tab. This independent tracker is an actual separate CSV
        # import, deliberately unrelated; importing it must not assign the original workbook's SKU rows.
        tracker, _ = self.connect(self.upload("independent-tracker-fixture.csv", TRACKER), "tracker")
        catalog = self.catalog_state()
        self.assertEqual({row["id"] for row in catalog["sources"]}, {source["id"], tracker["id"]})
        self.assertEqual(self.shipments(), {"ZZZZ0000000", "ZZZZ1000002", "ZZZZ1000004"})
        download = self.http.get(f"{API}/{source['id']}/download?original=true")
        self.assertEqual(download.status_code, 200)
        self.assertEqual(sha256(download.content).digest(), initial_hash)
        self.assertEqual(sha256(path.read_bytes()).digest(), initial_hash)
