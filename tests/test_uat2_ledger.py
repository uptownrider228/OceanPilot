"""Phase 04 二轮验收：全量台账统计和有界工具分页。"""

import unittest
from unittest.mock import Mock

from agent_tools import ITEM_LIMIT, LEDGER_TOOLS, SUMMARY_TOOL, LogisticsToolSession, ToolIO, tool_schemas
from agent_tools import validate_tool_call
from feishu_client import FeishuError
from internal_logistics import get_ledger_summary


def _row(store=None, contract=None, container=None, sku=None, **more):
    return {"store": store, "contract_number": contract, "ledger_container_number": container, "sku": sku, **more}


class LedgerSummaryTests(unittest.TestCase):
    def test_full_snapshot_deduplicates_identifiers_without_losing_leading_zero(self):
        rows = [
            _row("  Tokyo North  ", "IN002", "BOX-A", "0001"),
            _row("ＴＯＫＹＯ north", "in002", "box-a", "０００１"),
            _row("Austin", "IN003", "合同号重复,请核对", "1"),
            _row("#N/A", None, "#REF!", None),
            _row("Austin", "IN003", "ＢＯＸ－Ｂ", 1),
        ]
        self.assertEqual(get_ledger_summary(iter(rows)), {
            "stores": ["Tokyo North", "Austin"], "store_count": 2, "ledger_row_count": 5,
            "contract_count": 2, "unique_container_count": 2, "unique_sku_count": 2,
        })

    def test_summary_is_unscoped_and_never_uses_safecube(self):
        reader = Mock(return_value=[_row("Alpha"), _row("Beta"), _row("alpha")])
        upstream = Mock()
        session = LogisticsToolSession(reader=reader, safecube=upstream)
        session.set_item_page(offset=20, limit=5)
        payload = session.execute(SUMMARY_TOOL, None)
        lookup = session.execute("query_by_store", "Alpha")
        self.assertEqual(payload, {
            "source": "Feishu Sheets", "data_status": "ok", "ledger_row_count": 3,
            "stores": ["Alpha", "Beta"], "stores_truncated": False, "store_count": 2,
            "contract_count": 0, "unique_container_count": 0, "unique_sku_count": 0,
        })
        self.assertEqual(session.stats(), ToolIO(1, 0))
        self.assertEqual((lookup["data_status"], lookup["matched_item_rows"]), ("ok", 2))
        reader.assert_called_once_with()
        upstream.get_shipment.assert_not_called()

    def test_empty_ledger_and_read_failure_are_distinct(self):
        empty = LogisticsToolSession(reader=lambda: [])
        self.assertEqual(empty.execute(SUMMARY_TOOL, None)["store_count"], 0)
        failed = LogisticsToolSession(reader=Mock(side_effect=FeishuError("test details")))
        self.assertEqual(failed.execute(SUMMARY_TOOL, None),
                         {"data_status": "error", "error": "feishu_read_failed"})

    def test_bounded_store_preview_keeps_full_count(self):
        session = LogisticsToolSession(reader=lambda: [_row(f"Store {n}") for n in range(101)])
        result = session.execute(SUMMARY_TOOL)
        self.assertEqual(result["store_count"], 101)
        self.assertEqual(len(result["stores"]), 100)
        self.assertTrue(result["stores_truncated"])

    def test_zero_argument_native_tool_accepts_only_empty_json_object(self):
        schemas = tool_schemas(allowed_names={SUMMARY_TOOL})
        self.assertEqual(schemas[0]["function"]["name"], SUMMARY_TOOL)
        self.assertEqual(len(schemas), 1)
        self.assertEqual(schemas[0]["function"]["parameters"], {
            "type": "object", "properties": {}, "required": [], "additionalProperties": False,
        })
        self.assertEqual(validate_tool_call(SUMMARY_TOOL, " {} "), (None, None))
        for bad in ('{"store":"made up"}', '[]', 'null', '', '{} extra'):
            with self.subTest(bad=bad):
                self.assertEqual(validate_tool_call(SUMMARY_TOOL, bad), (None, "invalid_arguments"))
        self.assertEqual({s["function"]["name"] for s in tool_schemas(include_transport=False)}, LEDGER_TOOLS)
        self.assertEqual(tool_schemas(include_transport=False, allowed_names={"track_container"}), [])


class LedgerPagingTests(unittest.TestCase):
    def setUp(self):
        self.upstream = Mock()
        self.session = LogisticsToolSession(
            reader=lambda: [_row("Sample store", "C-1", f"BOX-{n % 2}", f"{n:04}", product_name=f"物料 {n}")
                            for n in range(84)],
            safecube=self.upstream,
        )

    def test_default_preview_and_explicit_page_keep_total_and_full_container_count(self):
        first = self.session.execute("query_by_store", "Sample store")
        self.assertEqual((len(first["items"]), first["item_offset"], first["item_next_offset"]),
                         (ITEM_LIMIT, 0, ITEM_LIMIT))
        self.session.set_item_page(offset=5, limit=10)
        page = self.session.execute("query_by_store", "Sample store")
        self.assertEqual([r["sku"] for r in page["items"]], [f"{n:04}" for n in range(5, 15)])
        self.assertEqual((page["matched_item_rows"], page["unique_containers"], page["item_next_offset"]),
                         (84, 2, 15))
        self.assertTrue(page["items_truncated"])
        self.assertEqual(self.session.stats(), ToolIO(1, 0))
        self.upstream.get_shipment.assert_not_called()

    def test_final_and_out_of_bounds_pages_do_not_fake_records(self):
        self.session.set_item_page(offset=80, limit=10)
        last = self.session.execute("query_by_contract", "C-1")
        self.assertEqual([r["sku"] for r in last["items"]], ["0080", "0081", "0082", "0083"])
        self.assertIsNone(last["item_next_offset"])
        self.session.set_item_page(offset=84, limit=10)
        beyond = self.session.execute("query_by_contract", "C-1")
        self.assertEqual(beyond["matched_item_rows"], 84)
        self.assertEqual(beyond["items"], [])
        self.assertIsNone(beyond["item_next_offset"])
        for offset, limit in ((-1, 3), (0, 0), (0, ITEM_LIMIT + 1), (True, 1)):
            with self.subTest(offset=offset, limit=limit), self.assertRaises(ValueError):
                self.session.set_item_page(offset=offset, limit=limit)
