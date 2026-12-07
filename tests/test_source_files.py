import csv
from datetime import datetime
from io import BytesIO, StringIO
import unittest
from zipfile import ZIP_DEFLATED, ZipFile

from openpyxl import Workbook, load_workbook

from internal_logistics import query_by_container, query_by_contract, query_by_sku, query_by_store
from source_files import (
    MAX_ROWS, SheetData, SourceFileError, edit_records, export_records, normalize_sheet,
    parse_upload, preview_sheet, statistics,
)


HEADINGS = ("合同号", "SKU", "中文品名", "数量", "数量单位", "目的门店", "集装箱号", "最新预计到港时间")


def xlsx(body):
    raw = BytesIO()
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "出运台账"
    sheet.append(HEADINGS)
    body(sheet)
    workbook.save(raw)
    workbook.close()
    return raw.getvalue()


def make_csv(headers, rows, *, delimiter=",", encoding="utf-8-sig"):
    raw = StringIO(newline="")
    writer = csv.writer(raw, delimiter=delimiter)
    writer.writerow(headers)
    writer.writerows(rows)
    return raw.getvalue().encode(encoding)


class ProviderTests(unittest.TestCase):
    def test_csv_gb18030_bilingual_rows_stats_and_default_queries_preserve_sku(self):
        rows = [
            ("SO001", "0007", "户外椅", "1,250", "PCS", "波士顿门店", "abcd1234567", "2026/5/2"),
            ("SO001", "0007", "户外椅", "", "PCS", "波士顿门店", "ABCD1234567", ""),
            ("SO002", "0008", "货物", "1.25", "斤", "", "ABCD1234568", "2026年12月5日 13:09:00+08:00"),
        ]
        encoded = make_csv(HEADINGS, rows, delimiter=";", encoding="gb18030")
        workbook = parse_upload("海运台账.CSV", encoded)
        self.assertEqual(workbook.kind, "csv")
        sheet = workbook.sheets[0]
        preview = preview_sheet(sheet, "ledger")
        self.assertTrue(preview["valid"])
        self.assertEqual(preview["mapping"]["sku"], 1)
        self.assertEqual(preview["sample"][0][1], "0007")
        model = normalize_sheet(sheet, "ledger", preview["mapping"])
        self.assertEqual(model.stats["unique_container_count"], 2)
        self.assertEqual(model.stats["unique_sku_count"], 2)
        self.assertEqual(model.stats["store_count"], 1)
        self.assertEqual(model.stats["contract_count"], 2)
        self.assertEqual(model.stats["ledger_row_count"], 3)
        self.assertEqual(len(query_by_sku(model.records, "0007")), 2)
        self.assertEqual(query_by_sku(model.records, "7"), [])
        self.assertEqual(len(query_by_store(model.records, "波士顿门店")), 2)
        self.assertEqual(len(query_by_container(model.records, "abcd1234567")), 2)
        self.assertEqual(len(query_by_contract(model.records, "so001")), 2)
        self.assertEqual(model.records[0]["quantity"], 1250)
        self.assertIsNone(model.records[1]["quantity"])
        self.assertEqual(model.records[0]["ledger_latest_eta"], "2026-05-02")
        self.assertEqual(model.records[2]["ledger_latest_eta"], "2026-12-05T13:09:00+08:00")

    def test_utf16_bom_tab_quoted_newlines_and_late_columns(self):
        workbook = parse_upload("test.csv", make_csv(["Container ID", "备注"], [
            ("ABCD1234567", "货物第一行\n下一行 test,quoted"),
        ], delimiter="\t", encoding="utf-16"))
        result = normalize_sheet(workbook.sheets[0], "tracker")
        self.assertEqual(result.records[0]["note"], "货物第一行\n下一行 test,quoted")

    def test_xlsx_visible_sheet_selection_numeric_padded_ids_and_excel_date(self):
        def fill(sheet):
            sheet.append(("SO1", 3, "A", 7, "PCS", "Atlanta", "ABCD1234567", datetime(2027, 1, 2, 15, 4)))
            sheet["B2"].number_format = "00000"
            sheet.parent.create_sheet("个人追踪").append(["Container ID"])
            sheet.parent.create_sheet("Hidden").sheet_state = "hidden"
        workbook = parse_upload("assets.xlsx", xlsx(fill))
        self.assertEqual([sheet.name for sheet in workbook.sheets], ["出运台账", "个人追踪"])
        sheet = workbook.sheet("sheet-1")
        model = normalize_sheet(sheet, "ledger")
        self.assertEqual(model.records[0]["sku"], "00003")
        self.assertEqual(model.records[0]["ledger_latest_eta"], "2027-01-02T15:04:00")
        with self.assertRaises(SourceFileError) as error:
            workbook.sheet("sheet-3")
        self.assertEqual(error.exception.code, "unknown_sheet")

    def test_xlsx_does_not_evaluate_uncached_formulas(self):
        workbook = parse_upload("no-eval.xlsx", xlsx(
            lambda sheet: sheet.append(("S", "001", "A", "=1+99", "pcs", "B", "ABCD0000001", "=TODAY()")),
        ))
        row = normalize_sheet(workbook.sheets[0], "ledger").records[0]
        self.assertIsNone(row["quantity"])
        self.assertIsNone(row["ledger_latest_eta"])

    def test_missing_required_mapping_is_previewable_but_blocks_commit(self):
        sheet = SheetData("sheet-a", "Data", (
            ("客户合同", "内部唯一代码", "说明字段", "包装实际值", "单位", "店", "内部箱"), 
            ("CON-1", "0001", "A", 2, "箱", "城店", "ABCD1234567"),
        ))
        preview = preview_sheet(sheet, "ledger")
        self.assertFalse(preview["valid"])
        self.assertIn("missing_field", [issue["code"] for issue in preview["issues"]])
        with self.assertRaises(SourceFileError) as error:
            normalize_sheet(sheet, "ledger")
        self.assertEqual(error.exception.code, "missing_field")
        mapping = dict(zip(("contract_number", "sku", "product_name", "quantity", "quantity_unit", "store",
                            "ledger_container_number"), range(7)))
        self.assertTrue(preview_sheet(sheet, "ledger", mapping)["valid"])
        self.assertEqual(normalize_sheet(sheet, "ledger", mapping).records[0]["sku"], "0001")

    def test_tracker_keeps_repeated_and_invalid_source_rows_and_flags_ambiguous_dates(self):
        raw = make_csv(("柜号", "ETA", "目的门店"), [
            ("ABCD1234567", "2027-01-02", "A"), ("abcd1234567", "2027-01-02", "B"),
            ("ABCD7654321", "5/7/2027", "C"), ("invalid", "2027-03-04", "D"),
            ("ZZZZ100000", "2026-12-20T02:30:00Z", "Sandbox"),
        ])
        data = normalize_sheet(parse_upload("个人.csv", raw).sheets[0], "tracker")
        self.assertEqual([row["container_number"] for row in data.records],
                         ["ABCD1234567", "ABCD1234567", "ABCD7654321", None, "ZZZZ100000"])
        self.assertIsNone(data.records[2]["eta"])
        self.assertEqual(data.records[3]["container_number_raw"], "invalid")
        self.assertEqual(data.records[4]["eta"], "2026-12-20T02:30:00+00:00")
        self.assertEqual(data.stats["unique_container_count"], 3)
        self.assertEqual(data.stats["missing_container_count"], 1)
        self.assertEqual({issue["code"] for issue in data.issues},
                         {"invalid_date", "duplicate_container", "invalid_container"})

    def test_no_granularity_shortcut_from_ledger_with_another_sku_alias(self):
        sheet = SheetData("sheet", "Shared", (("Container", "Item Code"), ("ABCD1234567", "001")))
        preview = preview_sheet(sheet, "tracker")
        self.assertFalse(preview["valid"])
        self.assertIn("wrong_granularity", [issue["code"] for issue in preview["issues"]])

    def test_rejects_dtd_and_engines_never_resolve_external_xml(self):
        payload = BytesIO()
        with ZipFile(payload, "w", compression=ZIP_DEFLATED) as archive:
            archive.writestr("[Content_Types].xml", '<?xml version="1.0"?><!DOCTYPE Types [<!ENTITY xxe SYSTEM "file:///secret">]><Types>&xxe;</Types>')
            archive.writestr("xl/workbook.xml", "<root/>")
        with self.assertRaises(SourceFileError) as error:
            parse_upload("danger.xlsx", payload.getvalue())
        self.assertEqual(error.exception.code, "invalid_xlsx")

    def test_bad_file_size_unsupported_csv_and_cell_limits(self):
        invalid = [("bad.xlsx", b"not a zip", "invalid_xlsx"),
                   ("bad.xls", b"data", "unsupported_file"),
                   ("bad.csv", b"a,b\x00", "invalid_csv"),
                   ("bad.csv", b"a,b\n\"" + b"x" * 5, "invalid_csv"),
                   ("big.csv", b"header\n" + b"x\n" * (MAX_ROWS + 1), "sheet_too_large")]
        for name, payload, code in invalid:
            with self.subTest(code=code), self.assertRaises(SourceFileError) as error:
                parse_upload(name, payload)
            self.assertEqual(error.exception.code, code)


class EditingTests(unittest.TestCase):
    def setUp(self):
        self.records = normalize_sheet(SheetData("fixture", "Tracker", (
            ("Container ID", "ETA", "Store", "备注"),
            ("ABCD1234567", "2027-01-02", "A", "=1+900"),
            ("ABCD1234568", "2027-01-03", "B", "@SUM(A1)"),
        )), "tracker").records

    def test_add_update_and_canonical_export_create_new_data_without_mutation(self):
        changed = edit_records("tracker", self.records, [
            {"action": "update", "source_row": 2, "values": {"eta": "2027/12/31", "transport_status": "ARRIVED"}},
            {"action": "add", "values": {"container_number": "abcd1234569", "store": "C"}},
        ])
        self.assertEqual(self.records[0]["eta"], "2027-01-02")
        self.assertEqual(changed[0]["eta"], "2027-12-31")
        self.assertEqual(statistics("tracker", changed)["unique_container_count"], 3)
        xbytes = export_records("tracker", changed, "xlsx")
        sheet = parse_upload("export.xlsx", xbytes).sheets[0]
        self.assertEqual(normalize_sheet(sheet, "tracker").records[0]["eta"], "2027-12-31")
        workbook = load_workbook(BytesIO(xbytes), read_only=True, data_only=False)
        self.addCleanup(workbook.close)
        row = list(workbook.active.iter_rows())[1]
        self.assertIn(("s", "=1+900"), [(c.data_type, c.value) for c in row])
        exported_csv = export_records("tracker", changed, "csv").decode("utf-8-sig")
        rows = list(csv.DictReader(StringIO(exported_csv, newline="")))
        self.assertEqual(rows[0]["Note"], "'=1+900")
        self.assertEqual(rows[1]["Note"], "'@SUM(A1)")

    def test_xlsx_text_sku_and_csv_raw_roundtrip(self):
        rows = normalize_sheet(SheetData("fixture", "Ledger", (HEADINGS, ("S", "00001", "X", 2, "pcs", "Y", "ABCD1234567"))),
                               "ledger").records
        for kind in ("xlsx", "csv"):
            sheet = parse_upload("out." + kind, export_records("ledger", rows, kind)).sheets[0]
            self.assertEqual(normalize_sheet(sheet, "ledger").records[0]["sku"], "00001")

    def test_remove_requires_explicit_allow_and_fails_closed_on_duplicate(self):
        remove = {"action": "delete", "source_rows": [2]}
        with self.assertRaises(SourceFileError) as error:
            edit_records("tracker", self.records, [remove])
        self.assertEqual(error.exception.code, "confirmation_required")
        self.assertEqual(len(edit_records("tracker", self.records, [remove], allow_destructive=True)), 1)
        with self.assertRaises(SourceFileError) as error:
            edit_records("tracker", self.records, [{"action": "add", "values": {"container_number": "ABCD1234567"}}])
        self.assertEqual(error.exception.code, "duplicate_container")
        self.assertEqual(len(self.records), 2)
