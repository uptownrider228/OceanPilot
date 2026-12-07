"""Synthetic workbooks exercise discovery, mapping and transactional local imports."""

from copy import deepcopy
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import quote

from fastapi.testclient import TestClient
from openpyxl import Workbook

from backend_api import create_app
from internal_logistics import LedgerUnavailable
from llm_config import ModelConfigError
from source_catalog import SourceCatalog
from source_files import normalize_sheet, parse_upload


ROOT = "/api/data-sources"


def fixture(*sheets, hidden=()):
    wb = Workbook()
    wb.remove(wb.active)
    for name, rows in sheets:
        sheet = wb.create_sheet(name)
        for row in rows:
            sheet.append(row)
        if name in hidden:
            sheet.sheet_state = "hidden"
    buf = BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


TRACKER = [("Container No", "Store ID", "Store Name", "Voyage", "POD", "Latest ETA", "ATA",
            "Original ETA", "Contract No", "Freight forwarder", "Carrier"),
           ("TCLU1234567", "00008", "North", "M5", "USNYC", "2027-04-09", None,
            "2027-04-07", "K1", "QA Forwarder", "QA Carrier")]
LEDGER = [("Contract No", "Container No", "SKU", "Product Name", "Quantity", "Unit", "Voyage", "POD",
           "Latest ETA", "ETA", "Original ETA", "Shipment Line ID", "Packing method"),
          ("K1", "TCLU1234567", "00034", "Gloves", 7, "CTN", "M5", "USNYC",
           "2027-04-08", "2027-04-08", "2027-04-07", "001", "=keep"),
          ("K2", "TCLU1234568", "00035", "Tools", 6, "PCS", None, None, None, None, None, "002", "carton")]
LEDGER_2 = [("Contract No", "SKU", "Product Name", "Quantity", "Unit", "ETA"),
            ("K3", "00036", "Packs", 1, "PCS", "2027-04-29")]


def selection(sheet_id, purpose, mapping=None, reuse=None):
    return {k: v for k, v in (("sheet_id", sheet_id), ("purpose", purpose), ("mapping", mapping),
                              ("reuse_source_id", reuse)) if v is not None}


class BatchLocalSources(unittest.TestCase):
    def setUp(self):
        self.tmp = self.enterContext(TemporaryDirectory())
        self.catalog = SourceCatalog(self.tmp, feishu_enabled=False)

        def no_online_models():
            raise ModelConfigError("test fixture")

        self.app = create_app(registry_factory=no_online_models, source_catalog_factory=lambda: self.catalog)

    def client(self):
        return self.enterContext(TestClient(self.app, base_url="http://127.0.0.1:8001", client=("127.0.0.1", 45678)))

    def upload(self, http, raw, name="wide.xlsx"):
        response = http.post(f"{ROOT}/upload", content=raw,
                             headers={"content-type": "application/octet-stream", "x-filename": quote(name)})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def commit(self, http, draft, *sheets, replace=()):
        return http.post(f"{ROOT}/connect-batch",
                         json={"draft_id": draft["draft_id"], "sheets": list(sheets), "replace_source_ids": list(replace)})

    def profile(self, http):
        return self.catalog.get(http.cookies.get("oceanpilot_local_profile"), create=False)[1]

    def test_discovers_all_workbook_tabs_without_autoloading_auxiliary_or_hidden_data(self):
        http = self.client()
        raw = fixture(("箱档", TRACKER), ("订单", LEDGER), ("Usage notes", [("Instructions",), ("Never data",)]),
                      ("Optional hidden area", LEDGER_2), hidden=("Optional hidden area",))
        draft = self.upload(http, raw)
        self.assertEqual([s["name"] for s in draft["sheets"]], ["箱档", "订单", "Usage notes", "Optional hidden area"])
        self.assertEqual(draft["sheets"][0]["headers"][1], "Store ID")
        self.assertEqual(draft["sheets"][0]["row_count"], 1)
        self.assertEqual(draft["sheets"][1]["sample_rows"][0][2], "00034")
        self.assertEqual([s["business_suitable"] for s in draft["sheets"]], [True, True, False, False])
        self.assertTrue(draft["sheets"][-1]["hidden"])
        self.assertEqual(http.get(ROOT).json()["sources"], [])

    def test_mixed_and_additional_same_grain_with_exact_field_location(self):
        http = self.client()
        raw = fixture(("Container East", TRACKER), ("Sheet name not a discriminator", LEDGER), ("Other area", LEDGER_2))
        draft = self.upload(http, raw)
        tracker, ledger, extra = [sheet["id"] for sheet in draft["sheets"]]
        preview = http.post(f"{ROOT}/preview", json={"draft_id": draft["draft_id"], **selection(ledger, "ledger")}).json()
        custom = {**preview["mapping"], "custom_12": 12}
        imported = self.commit(http, draft, selection(tracker, "tracker"), selection(ledger, "ledger", custom),
                               selection(extra, "ledger"))
        self.assertEqual(imported.status_code, 200, imported.text)
        data = imported.json()
        self.assertEqual(data["generation"], 1)
        self.assertEqual(len(data["sources"]), 3)
        self.assertEqual(len({source["workbook_id"] for source in data["sources"]}), 1)
        profile = self.profile(http)
        inventory = profile.query_inventory(generation=1)
        snapshot = inventory["snapshot"]
        self.assertEqual((len(snapshot.ledgers), len(snapshot.trackers)), (2, 1))
        self.assertEqual(len(snapshot.items), 3)
        self.assertEqual(snapshot.validation()["known_containers"], 2)
        row = next(item for item in snapshot.items if item["sku"] == "00034")
        self.assertEqual(row["source_ref"]["row"], 2)
        self.assertEqual(row["source_ref"]["source_id"], data["sources"][1]["id"])
        self.assertEqual(row["source_ref"]["revision"], 1)
        self.assertIsNone(row.get("custom_fields", {}).get("custom_12"))  # an uncalculated formula stays absent
        tracking = snapshot.tracker_rows[0]
        self.assertEqual((tracking["store_id"], tracking["store"], tracking["forwarder"], tracking["carrier"]),
                         ("00008", "North", "QA Forwarder", "QA Carrier"))
        fields = data["sources"][0]["fields"]
        self.assertIn({"key": "store", "canonical_key": "store_name", "column": 2, "original_header": "Store Name",
                       "status": "available"}, fields)
        self.assertIn({"key": "ata", "canonical_key": "ata", "column": 6, "original_header": "ATA",
                       "status": "empty"}, fields)
        self.assertEqual({issue["field"] for issue in snapshot.issues}, {"eta_latest"})
        self.assertEqual(snapshot.issues[0]["tracker"]["source_id"], data["sources"][0]["id"])
        other_row = next(item for item in snapshot.items if item["sku"] == "00036")
        self.assertEqual(other_row["source_ref"]["row"], row["source_ref"]["row"])
        self.assertEqual(snapshot.scope_issues([other_row]), [])
        self.assertEqual(snapshot.scope_issues([row])[0]["field"], "eta_latest")
        originals = tuple(profile.path.glob("*.original"))
        self.assertEqual(len(originals), 1)
        self.assertEqual(originals[0].read_bytes(), raw)
        first = data["sources"][0]["id"]
        self.assertEqual(http.delete(f"{ROOT}/{first}").status_code, 204)
        self.assertTrue(originals[0].exists())
        second = data["sources"][1]["id"]
        self.assertEqual(http.get(f"{ROOT}/{second}/download?original=true").content, raw)
        self.assertIn("Packing method", http.get(f"{ROOT}/{second}/download?format=csv").text)

    def test_upload_must_not_mix_old_new_on_validation_storage_failure_or_unauthorized_replacement(self):
        http = self.client()
        current = self.upload(http, fixture(("Live", LEDGER)))
        old = self.commit(http, current, selection("sheet-1", "ledger")).json()["sources"][0]["id"]
        new = self.upload(http, fixture(("Valid", LEDGER_2), ("Notes", [("one thing",), ("another",)])))
        preview_failure = self.commit(http, new, selection("sheet-1", "ledger"),
                                      selection("sheet-2", "tracker"), replace=[old])
        self.assertEqual(preview_failure.status_code, 422)
        self.assertEqual(http.get(ROOT).json()["generation"], 1)
        self.assertEqual([source["id"] for source in http.get(ROOT).json()["sources"]], [old])
        profile = self.profile(http)
        before = sorted(file.name for file in profile.path.iterdir())
        with patch.object(profile, "_save", side_effect=OSError("offline QA fixture")):
            storage_failure = self.commit(http, new, selection("sheet-1", "ledger"), replace=[old])
        self.assertEqual(storage_failure.status_code, 503)
        self.assertEqual(sorted(file.name for file in profile.path.iterdir()), before)
        other = self.client()
        external = self.upload(other, fixture(("Isolated", TRACKER)))
        blocked = self.commit(other, external, selection("sheet-1", "tracker"), replace=[old])
        self.assertEqual(blocked.status_code, 404)
        self.assertEqual(other.get(ROOT).json()["sources"], [])
        replaced = self.commit(http, new, selection("sheet-1", "ledger"), replace=[old])
        self.assertEqual(replaced.status_code, 200, replaced.text)
        self.assertEqual(replaced.json()["generation"], 2)
        with self.assertRaises(LedgerUnavailable):
            profile.query_inventory(generation=1)
        self.assertEqual([row["sku"] for row in profile.query_inventory()["snapshot"].items], ["00036"])

    def test_reuses_same_mapping_despite_renamed_tab_but_rechecks_shape_and_duplicate_source(self):
        http = self.client()
        one = self.upload(http, fixture(("First", TRACKER)))
        old = self.commit(http, one, selection("sheet-1", "tracker")).json()["sources"][0]["id"]
        repeated = self.commit(http, one, selection("sheet-1", "tracker"))
        self.assertEqual(repeated.status_code, 409)
        second = self.upload(http, fixture(("Renamed", TRACKER)))
        preview = http.post(f"{ROOT}/preview", json={"draft_id": second["draft_id"],
                           **selection("sheet-1", "tracker", reuse=old)})
        self.assertTrue(preview.json()["mapping_reused"], preview.text)
        changed_rows = [tuple(reversed(row)) for row in TRACKER]
        reordered = self.upload(http, fixture(("Renamed", changed_rows)))
        stale = self.commit(http, reordered, selection("sheet-1", "tracker", reuse=old), replace=[old])
        self.assertEqual(stale.json()["error"]["code"], "mapping_structure_changed")
        refreshed = self.commit(http, reordered, selection("sheet-1", "tracker"), replace=[old])
        self.assertEqual(refreshed.status_code, 200, refreshed.text)
        self.assertEqual(self.profile(http).query_inventory()["snapshot"].tracker_rows[0]["container_number"],
                         "TCLU1234567")

    def test_legacy_manifest_migrates_in_memory_and_keeps_original_intact(self):
        http = self.client()
        raw = b"Store Name,Container No\nTest only,TCLU1234567\n"
        draft = self.upload(http, raw, name="track.csv")
        source = self.commit(http, draft, selection("sheet-1", "tracker")).json()["sources"][0]
        profile = self.profile(http)
        db = profile.path / "profile.json"
        old = json.loads(db.read_text())
        old_source = deepcopy(old["sources"][source["id"]])
        old_source = {k: v for k, v in old_source.items()
                      if k not in {"headers", "issues", "structure", "workbook_id", "file_fingerprint"}}
        original = profile._original_path(profile._sources[source["id"]])
        original.rename(profile.path / f"{source['id']}.original")
        db.write_text(json.dumps({**old, "sources": {"tracker": old_source}}))
        fresh_catalog = SourceCatalog(Path(self.tmp), feishu_enabled=False)
        restored = fresh_catalog.get(profile.path.name, create=False)[1]
        self.assertEqual(restored.find_source("tracker").id, source["id"])
        self.assertEqual(restored.download(source["id"], "csv", True)[0], raw)
        self.assertEqual(restored.business_snapshot().tracker_rows[0]["container_number"], "TCLU1234567")
        self.assertIn("tracker", json.loads(db.read_text())["sources"])  # read-only migration

    def test_generic_forecast_is_not_relabelled_and_custom_text_can_be_edited_and_exported(self):
        catalog = SourceCatalog(Path(self.tmp) / "isolated", feishu_enabled=False)
        profile = catalog.get(None)[1]
        raw = b"Container No,ETA,Latest ETA,Original ETA,ATA,ATD,Custom process\nTCLU1234567,2027-01-16,2027-01-17,2027-01-15,2027-01-18,2027-01-01,locally staged\n"
        workbook = parse_upload("timings.csv", raw)
        normalized = normalize_sheet(workbook.sheets[0], "tracker")
        row = normalized.records[0]
        self.assertEqual([row[k] for k in ("eta","latest_eta","original_eta","ata","atd")],
                         ["2027-01-16", "2027-01-17", "2027-01-15", "2027-01-18", "2027-01-01"])
        draft = profile.upload("timings.csv", raw)
        mapping = {**normalized.mapping, "custom_6": 6}
        saved = profile.connect_batch(draft["draft_id"], [selection("sheet-1", "tracker", mapping)])["sources"][0]
        profile.edit(saved["id"], [{"action": "update", "source_row": 2, "values": {"custom_6": "=literal"}}])
        self.assertIn("'=literal", profile.download(saved["id"], "csv", False)[0].decode("utf-8-sig"))
        self.assertEqual(profile.download(saved["id"], "csv", True)[0], raw)
        visible = profile.query_inventory()["sources"][0]
        self.assertIn("custom_6", visible["available_fields"])


if __name__ == "__main__":
    unittest.main()
