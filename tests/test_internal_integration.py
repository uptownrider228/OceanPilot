"""Phase 03 离线测试。台账行是合成的；沙盒响应复用 Phase 02 的实测样本。"""

import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import Mock, patch

from feishu_client import FeishuCliReader, FeishuError, SheetGrid
from internal_logistics import (
    get_unique_containers, query_by_container, query_by_contract, query_by_sku, query_by_store,
    read_feishu_sheet,
)
import logistics_tools
from safecube_client import SafecubeError, ShipmentResponse
from shipment_integration import SandboxMappingError, track_contract_shipments, track_store_shipments


HEADERS = ["合同号/发票号", "SKU", "中文品名", "数量", "数量单位", "目的门店", "集装箱号", "原始预计到港时间"]
A, B, BAD, NO_DATA = ("ZZZZ0000000", "ZZZZ1000001", "ZZZZ0000001", "ZZZZ0000002")
FIXTURES = Path(logistics_tools.__file__).parent / "tests" / "fixtures"
CAPTURED = "2026-11-29T16:58:02+00:00"


def grid(rows):
    reader = Mock()
    reader.read_grid.return_value = SheetGrid("模拟出口台账", 1, rows)
    return reader


def example_records():
    same_item = ["PO-1", "00042", "示例 A", "1,250", "CTN", "示例门店", "DEMO-C1", "2026-12-10"]
    return read_feishu_sheet(reader=grid([
        (1, HEADERS), (2, same_item), (3, same_item),
        (4, ["PO-1", "00043", "示例 B", "1.5", "PCS", "示例门店", "demo-c2", None]),
        (5, ["PO-2", "00042", "示例 A", "0", "CTN", "第二门店", "DEMO-C3", None]),
        (6, ["PO-3", "０００００", "待装柜", "暂无", "PCS", "第三门店", "未匹配到合同号"]),
        (7, [None] * len(HEADERS)),
    ]))


def fixture_client():
    def request(number):
        if number == BAD:
            raise SafecubeError("provider", "供应商错误", http_status=400, code="AUTO_CANT_DETECT_SEALINE")
        raw = (FIXTURES / f"{number}.json").read_text(encoding="utf-8")
        return ShipmentResponse(number, json.loads(raw), raw, 200, CAPTURED,
                                "SEALINE_HASNT_PROVIDE_INFO" if number == NO_DATA else None)
    client = Mock()
    client.get_shipment.side_effect = request
    return client


class InternalTests(unittest.TestCase):
    def test_store_and_contract_keep_duplicate_material_lines(self):
        rows = example_records()
        self.assertEqual(len(rows), 5)
        self.assertEqual([r["source_row"] for r in query_by_store(rows, " 示例门店 ")], [2, 3, 4])
        self.assertEqual([r["sku"] for r in query_by_contract(rows, "ｐｏ-１")], ["00042", "00042", "00043"])
        self.assertEqual(rows[0]["quantity"], 1250)
        self.assertEqual(rows[2]["quantity"], 1.5)
        self.assertEqual(rows[3]["quantity"], 0)

    def test_sku_exact_and_leading_zero_container_match_casefolded(self):
        rows = example_records()
        self.assertEqual([r["contract_number"] for r in query_by_sku(rows, "00042")], ["PO-1", "PO-1", "PO-2"])
        self.assertEqual(query_by_sku(rows, "42"), [])
        self.assertEqual(query_by_sku(rows, "00000")[0]["sku"], "０００００")
        self.assertEqual(len(query_by_container(rows, " demo-c1 ")), 2)
        self.assertEqual(get_unique_containers(rows), ["DEMO-C1", "demo-c2", "DEMO-C3"])

    def test_blank_and_invalid_quantity_values(self):
        row = example_records()[-1]
        self.assertIsNone(row["ledger_container_number"])
        self.assertIsNone(row["quantity"])
        self.assertEqual(row["quantity_raw"], "暂无")
        self.assertEqual(query_by_contract([row], ""), [])
        self.assertEqual(read_feishu_sheet(reader=grid([(1, HEADERS), (2, [None] * len(HEADERS))])), [])
        self.assertEqual(read_feishu_sheet(reader=grid([(1, [None])])), [])

    def test_reordered_headers_are_used_by_name(self):
        head = list(reversed(HEADERS))
        vals = list(reversed(["PO", "001", "产品", "1,2", "PCS", "门店", "DEMO-C1", None]))
        r, = read_feishu_sheet(reader=grid([(1, head), (10, vals)]))
        self.assertEqual((r["source_row"], r["sku"], r["store"]), (10, "001", "门店"))
        self.assertIsNone(r["quantity"])
        self.assertEqual(r["quantity_raw"], "1,2")

    def test_bad_schema_is_not_silently_shifted(self):
        with self.assertRaises(FeishuError):
            read_feishu_sheet(reader=grid([(1, HEADERS + ["SKU"])]))


class CliReaderTests(unittest.TestCase):
    def responses(self, *, revision=4, complete=True, resource_type="sheet"):
        def run(args, **kwargs):
            self.assertNotIn("SAFECUBE_API_KEY", kwargs["env"])
            self.assertIn("--as", args)
            if args[2] == "+workbook-info":
                data = {"revision": 4, "sheets": [
                    {"sheet_name": "模拟出口台账", "resource_type": resource_type,
                     "sheet_id": "fixture-sheet", "row_count": 2, "column_count": 2},
                ]}
            else:
                self.assertEqual(args[2], "+cells-get")
                self.assertIn("A1:B2", args)
                self.assertIn("value,style", args)
                name = args[args.index("--output-path") + 1]
                (Path(kwargs["cwd"]) / name).write_text(json.dumps({
                    "revision": revision, "has_more": False, "ranges": [
                        {"truncated": False, "col_indices": ["A", "B"], "row_indices": [1, 2],
                         "cells": [[{"value": "合同号/发票号"}, {"value": "SKU"}],
                                   [{"value": "PO-1"}, {"value": "00042"}]]},
                    ],
                }))
                data = {"complete": complete}
            return subprocess.CompletedProcess(args, 0, json.dumps({"ok": True, "data": data}), "")
        return run

    def test_adapter_uses_read_only_commands_and_keeps_exact_text(self):
        with patch("feishu_client.subprocess.run", side_effect=self.responses()) as run:
            r = FeishuCliReader("test-resource-id").read_grid()
        self.assertEqual(r.rows[-1], (2, ["PO-1", "00042"]))
        self.assertEqual([c.args[0][2] for c in run.call_args_list], ["+workbook-info", "+cells-get"])

    def test_truncated_or_concurrent_changes_are_not_used(self):
        for kwargs in ({"complete": False}, {"revision": 9}):
            with self.subTest(kwargs=kwargs), patch("feishu_client.subprocess.run", side_effect=self.responses(**kwargs)):
                with self.assertRaises(FeishuError):
                    FeishuCliReader("test-resource-id").read_grid()

    def test_non_sheet_rejected(self):
        with patch("feishu_client.subprocess.run", side_effect=self.responses(resource_type="bitable")) as run:
            with self.assertRaises(FeishuError):
                FeishuCliReader("test-resource-id").read_grid()
            self.assertEqual(run.call_count, 1)

    def test_cli_error_does_not_echo_command_output(self):
        failure = subprocess.CompletedProcess([], 3, '{"ok":false,"hint":"sensitive-debug-marker"}', "secret")
        with patch("feishu_client.subprocess.run", return_value=failure):
            with self.assertRaises(FeishuError) as error:
                FeishuCliReader("test-resource-id").read_grid()
        self.assertNotIn("sensitive-debug-marker", str(error.exception))


class IntegrationTests(unittest.TestCase):
    def test_one_contract_multiple_cabinets_and_many_skus(self):
        client = fixture_client()
        result = track_contract_shipments("PO-1", records=example_records(),
                                          mapping={"DEMO-C1": A, "DEMO-C2": B}, client=client)
        self.assertEqual(result["data_status"], "ok")
        self.assertEqual([c.args[0] for c in client.get_shipment.call_args_list], [A, B])
        self.assertEqual(result["summary"]["matched_item_rows"], 3)
        self.assertEqual([x["matched_item_rows"] for x in result["shipments"]], [2, 1])
        self.assertEqual([item["shipment_ref"] for item in result["items"]], ["DEMO-C1", "DEMO-C1", "demo-c2"])
        first, second = result["shipments"]
        self.assertEqual((first["ledger_container_number"], first["sandbox_query_number"]), ("DEMO-C1", A))
        self.assertTrue(first["tracking"]["events"])
        self.assertIsNotNone(first["tracking"]["schedule"]["eta"])
        self.assertEqual(second["tracking"]["container_number"], "MRSU5082883")
        self.assertTrue(second["tracking"]["source"]["simulated"])
        self.assertFalse(result["source"]["eta_comparable_to_ledger"])
        self.assertEqual(result["items"][0]["ledger_original_eta"], "2026-12-10")

    def test_partial_provider_failure_does_not_drop_items_or_success(self):
        client = fixture_client()
        result = track_store_shipments("示例门店", records=example_records(),
                                       mapping={"DEMO-C1": BAD, "DEMO-C2": A}, client=client)
        self.assertEqual(result["data_status"], "partial")
        self.assertEqual(len(result["items"]), 3)
        self.assertEqual([x["data_status"] for x in result["shipments"]], ["error", "ok"])
        self.assertEqual(result["shipments"][0]["error"]["http_status"], 400)
        self.assertEqual(result["summary"]["external_requests"], 2)

    def test_same_sandbox_alias_also_makes_only_one_request(self):
        client = fixture_client()
        result = track_contract_shipments("PO-1", records=example_records(),
                                          mapping={"DEMO-C1": A, "DEMO-C2": A}, client=client)
        client.get_shipment.assert_called_once_with(A)
        self.assertEqual(result["summary"]["unique_containers"], 2)
        self.assertEqual(result["summary"]["external_requests"], 1)

    def test_no_data_and_unmapped_are_explicit(self):
        client = fixture_client()
        result = track_contract_shipments("PO-1", records=example_records(), mapping={"DEMO-C2": NO_DATA}, client=client)
        self.assertEqual(result["data_status"], "no_tracking")
        self.assertEqual([item["data_status"] for item in result["shipments"]], ["unmapped", "no_data"])
        self.assertIsNone(result["shipments"][0]["tracking"])
        self.assertEqual(result["shipments"][1]["tracking"]["no_data_reason"], "SEALINE_HASNT_PROVIDE_INFO")
        client.get_shipment.assert_called_once_with(NO_DATA)

    def test_not_found_and_empty_never_call_external(self):
        client = fixture_client()
        self.assertEqual(track_store_shipments("不存在", records=example_records(), client=client)["data_status"], "not_found")
        self.assertEqual(track_contract_shipments("PO-1", records=[], client=client)["data_status"], "empty_ledger")
        result = track_contract_shipments("PO-3", records=example_records(), client=client)
        self.assertEqual(result["summary"]["items_without_container"], 1)
        self.assertIsNone(result["items"][0]["shipment_ref"])
        client.get_shipment.assert_not_called()

    def test_real_looking_number_is_never_implicitly_sent(self):
        client = fixture_client()
        result = track_contract_shipments("PO-2", records=example_records(), mapping={}, client=client)
        self.assertEqual(result["shipments"][0]["data_status"], "unmapped")
        with self.assertRaises(SandboxMappingError):
            track_contract_shipments("PO-2", records=example_records(), mapping={"DEMO-C3": "MRSU5082883"}, client=client)
        client.get_shipment.assert_not_called()
