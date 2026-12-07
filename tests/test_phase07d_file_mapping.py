"""Field-level and workbook import checks for enterprise file variability."""

import unittest

from source_files import (
    SheetData, describe_sheet, edit_records, export_records, normalize_sheet, parse_upload, preview_sheet,
)


def sheet(*rows):
    return SheetData("sheet-1", "Any name", tuple(rows))


class FlexibleMappingTests(unittest.TestCase):
    def test_recommends_bilingual_fields_without_treating_invoice_as_contract(self):
        source = sheet(("Contract No.", "发票号", "Material Code", "中文品名", "箱号", "装柜编号",
                        "Destination Store", "数量", "UOM", "Vessel Name", "预计到港时间"),
                       ("C1", "I9", "00001", "椅子", "mscu 123456-7", "LOT-008", "东区", 10, "PCS", "Ocean Star",
                        "2027/02/03"))
        self.assertEqual(describe_sheet(source), {"suggested_purpose": "ledger", "header_row": 1})
        result = normalize_sheet(source, "ledger")
        row = result.records[0]
        self.assertEqual((row["contract_number"], row["invoice_number"], row["loading_number"]),
                         ("C1", "I9", "LOT-008"))
        self.assertEqual((row["sku"], row["ledger_container_number"], row["eta"]),
                         ("00001", "MSCU1234567", "2027-02-03"))
        self.assertIsNone(row["ledger_latest_eta"])

    def test_combined_reference_remains_untyped_until_explicit_operator_mapping(self):
        source = sheet(("合同号/发票号", "SKU"), ("001", "0001"))
        default = preview_sheet(source, "ledger")
        self.assertTrue(default["valid"])
        self.assertIn("untyped_reference", {issue["code"] for issue in default["issues"]})
        self.assertEqual(default["stats"]["contract_count"], 0)
        self.assertEqual(default["stats"]["invoice_count"], 0)
        self.assertEqual(default["stats"]["untyped_reference_count"], 1)
        selected = normalize_sheet(source, "ledger", {"invoice_number": 0, "sku": 1})
        self.assertEqual(selected.records[0]["invoice_number"], "001")
        self.assertIsNone(selected.records[0]["contract_number"])

    def test_loading_reference_cannot_masquerade_as_container_even_with_standard_shape(self):
        source = sheet(("装柜编号", "合同号", "柜号"), ("ABCD1234567", "A1", "DEMO-LOADING-LABEL"))
        preview = preview_sheet(source, "tracker", {"container_number": 0, "contract_number": 1})
        self.assertFalse(preview["valid"])
        self.assertIn("mismapped_identifier", {issue["code"] for issue in preview["issues"]})
        result = normalize_sheet(source, "tracker")
        self.assertEqual(result.records[0]["loading_number"], "ABCD1234567")
        self.assertIsNone(result.records[0]["container_number"])
        self.assertEqual(result.records[0]["container_number_raw"], "DEMO-LOADING-LABEL")
        self.assertEqual(result.stats["missing_container_count"], 1)
        self.assertEqual(result.stats["invalid_container_count"], 1)

    def test_accepts_missing_fields_without_inventing_values(self):
        ledger = normalize_sheet(sheet(("SKU", "Product Name"), ("0007", "Chair")), "ledger")
        self.assertEqual(ledger.stats["available_fields"], ["sku", "product_name"])
        self.assertEqual(ledger.stats["missing_container_count"], 1)
        self.assertIsNone(ledger.records[0]["ledger_container_number"])
        tracker = normalize_sheet(sheet(("Loading Plan No.", "ETA"), ("0041", "2027-01-02")), "tracker")
        self.assertEqual(tracker.records[0]["loading_number"], "0041")
        self.assertEqual(tracker.stats["unique_container_count"], 0)
        self.assertIsNone(tracker.records[0]["container_number"])

    def test_title_row_auto_detection_keeps_physical_rows_and_audit_has_no_suggestion(self):
        source = parse_upload("title.csv", "2027 Export\n\nSKU;中文品名;合同号\n0007;船灯;C1\n".encode()).sheets[0]
        preview = preview_sheet(source, "ledger")
        self.assertEqual(preview["header_row"], 3)
        self.assertEqual(preview["suggested_purpose"], "ledger")
        self.assertEqual(preview["sample"][0], ["0007", "船灯", "C1"])
        self.assertEqual(normalize_sheet(source, "ledger").records[0]["source_row"], 4)
        review = sheet(("SKU", "中文品名", "原始文件", "编码品名核对"), ("001", "测试", "测试.xlsx", "一致"))
        self.assertIsNone(describe_sheet(review)["suggested_purpose"])

    def test_reused_container_keeps_both_shipment_rows_and_edited_export_keeps_raw_invalid_id(self):
        source = sheet(("Container No.", "Contract No.", "Voyage", "ETD"),
                       ("MSCU1234567", "C1", "V1", "2026-05-01"),
                       ("MSCU1234567", "C5", "V7", "2027-05-01"),
                       ("internal-ref", "C8", "V8", "2027-06-01"))
        result = normalize_sheet(source, "tracker")
        self.assertEqual([r["source_row"] for r in result.records], [2, 3, 4])
        self.assertEqual(result.stats["unique_container_count"], 1)
        self.assertEqual(result.stats["missing_container_count"], 1)
        changed = edit_records("tracker", result.records, [
            {"action": "update", "source_row": 3, "values": {"transport_status": "ARRIVED"}},
        ])
        data = export_records("tracker", changed, "csv")
        reimported = normalize_sheet(parse_upload("copy.csv", data).sheets[0], "tracker")
        self.assertEqual(reimported.records[1]["transport_status"], "ARRIVED")
        self.assertEqual(reimported.records[2]["container_number_raw"], "internal-ref")

    def test_empty_import_candidate_cannot_replace_previous_revision(self):
        preview = preview_sheet(sheet(("SKU", "Product Name", "数量"), (None, None, 0)), "ledger")
        self.assertFalse(preview["valid"])
        self.assertIn("no_records", {issue["code"] for issue in preview["issues"]})
