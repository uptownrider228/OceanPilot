import re
import unittest
from unittest.mock import Mock

from agent_answer import render_answer
from agent_intent import query_scope
from agent_paging import ItemPage, MAX_ITEM_PAGE_SIZE, is_page_followup, parse_item_page
from agent_tools import LogisticsToolSession


class ItemPagingTest(unittest.TestCase):
    STORE = "测试门店甲"
    ROWS = [
        {"store": "测试门店甲", "contract_number": "K-002", "ledger_container_number": "UAT2001",
         "sku": f"SKU-{n:03}", "product_name": f"样品 {n}", "quantity": n, "quantity_unit": "箱"}
        for n in range(1, 85)
    ]

    def result(self, prompt, *, previous=None, use_default_tool_preview=False):
        page = parse_item_page(prompt, previous=previous)
        safecube = Mock()
        session = LogisticsToolSession(reader=lambda: self.ROWS, safecube=safecube)
        if not use_default_tool_preview:
            session.set_item_page(offset=page.offset, limit=page.limit)
        result = session.execute("query_by_store", self.STORE)
        answer = render_answer(prompt, [("query_by_store", {"store": self.STORE}, result)],
                               scope=query_scope(prompt), page=page)
        self.assertEqual(session.stats().feishu_reads, 1)
        self.assertEqual(session.stats().safecube_requests, 0)
        safecube.get_shipment.assert_not_called()
        return page, result, answer

    def test_user_counts_3_5_10_in_real_renderer_with_pre_sliced_tool_payload(self):
        for requested, prompt in (
            (3, "举三个商品的明细"),
            (5, "查这家门店的前五个商品明细"),
            (10, "请显示前１０个商品"),
            (10, "这家门店商品列前十"),
            (5, "Show the first five products"),
            (10, "Show 10 item rows"),
        ):
            with self.subTest(prompt=prompt):
                page, payload, answer = self.result(prompt)
                self.assertEqual(page.limit, requested)
                self.assertEqual(payload["matched_item_rows"], 84)
                self.assertEqual(len(payload["items"]), requested)
                self.assertEqual(re.findall(r"SKU-\d{3}", answer),
                                 [f"SKU-{n:03}" for n in range(1, requested + 1)])

    def test_default_model_preview_does_not_skip_rows_on_next_page(self):
        previous, payload, answer = self.result("查询商品明细", use_default_tool_preview=True)
        self.assertEqual(len(payload["items"]), 18)
        self.assertEqual(len(re.findall(r"SKU-\d{3}", answer)), 3)
        page, _, answer = self.result("下一页", previous=previous)
        self.assertEqual((page.offset, page.limit), (3, 3))
        self.assertEqual(re.findall(r"SKU-\d{3}", answer), ["SKU-004", "SKU-005", "SKU-006"])

    def test_next_and_previous_page_offsets_do_not_confuse_one_and_page_one(self):
        initial = ItemPage(offset=10, limit=5)
        cases = {"下一页": (15, 5), "上一页": (5, 5), "下一批": (15, 5), "第2页": (5, 5),
                 "再给我七条": (15, 7), "more": (15, 5), "page five": (20, 5),
                 "next 10 rows": (15, 10)}
        for prompt, expected in cases.items():
            with self.subTest(prompt=prompt):
                self.assertTrue(is_page_followup(prompt))
                page = parse_item_page(prompt, previous=initial)
                self.assertEqual((page.offset, page.limit), expected)

    def test_page_number_and_row_range(self):
        for prompt, rows in (("每页五条，第二页", range(6, 11)),
                             ("第六到第十条", range(6, 11)),
                             ("Show rows ６–１０", range(6, 11))):
            with self.subTest(prompt=prompt):
                _, _, answer = self.result(prompt)
                self.assertEqual(re.findall(r"SKU-\d{3}", answer), [f"SKU-{n:03}" for n in rows])

    def test_large_and_all_requests_are_bounded_and_continuable(self):
        for prompt in ("列前两百个商品", "展示全部商品明细", "show twenty-one rows"):
            with self.subTest(prompt=prompt):
                page, payload, answer = self.result(prompt)
                self.assertEqual(page.limit, MAX_ITEM_PAGE_SIZE)
                self.assertEqual(len(payload["items"]), MAX_ITEM_PAGE_SIZE)
                self.assertEqual(len(re.findall(r"SKU-\d{3}", answer)), MAX_ITEM_PAGE_SIZE)
                self.assertIn("18", answer)
                self.assertTrue("下一页" in answer or "next page" in answer)
        page, _, answer = self.result("每页25条，第2页")
        self.assertEqual((page.offset, page.limit), (25, 18))
        self.assertIn("SKU-026", answer)
        self.assertNotIn("SKU-025", answer)

    def test_final_and_beyond_end_pages_do_not_invent_items(self):
        page, _, answer = self.result("第八十一到第九十行")
        self.assertEqual((page.offset, page.limit), (80, 10))
        self.assertEqual(re.findall(r"SKU-\d{3}", answer), ["SKU-081", "SKU-082", "SKU-083", "SKU-084"])
        self.assertIn("已到末页", answer)
        self.assertNotIn("下一页", answer)
        _, _, answer = self.result("第九十一到第一百行")
        self.assertNotRegex(answer, r"SKU-\d{3}")
        self.assertIn("没有商品记录", answer)

    def test_item_identifier_does_not_set_page_size(self):
        prompt = "查询 SKU 000900017 对应的商品名称"
        self.assertEqual(parse_item_page(prompt), ItemPage())
        self.assertFalse(is_page_followup(prompt))

    def test_summary_uses_observed_fields_and_geo_scope_is_explicit(self):
        session = LogisticsToolSession(reader=lambda: self.ROWS)
        summary = session.execute("get_ledger_summary")
        self.assertEqual(summary["store_count"], 1)
        prompt = "台账里有几个海外门店"
        answer = render_answer(prompt, [("get_ledger_summary", {}, summary)], scope=query_scope(prompt),
                               summary_fields=("stores",))
        self.assertIn(self.STORE, answer)
        self.assertIn("去重门店数：1", answer)
        self.assertIn("未额外按国家或地区筛选", answer)
        self.assertNotIn("去重柜号数", answer)
        full_answer = render_answer("请统计台账", [("get_ledger_summary", {}, summary)],
                                    scope=query_scope("请统计台账"))
        self.assertIn("去重合同号数：1", full_answer)
        self.assertIn("去重柜号数：1", full_answer)
        self.assertIn("去重 SKU 数：84", full_answer)

    def test_cabinet_only_uses_distinct_container_count_not_item_rows(self):
        session = LogisticsToolSession(reader=lambda: self.ROWS)
        result = session.execute("query_by_store", self.STORE)
        prompt = "这家店有哪些柜号？"
        answer = render_answer(prompt, [("query_by_store", {"store": self.STORE}, result)],
                               scope=query_scope(prompt), cabinet_only=True)
        self.assertIn("UAT2001", answer)
        self.assertIn("去重柜号数：1", answer)
        self.assertNotIn("样品", answer)
        self.assertNotIn("84", answer)


if __name__ == "__main__":
    unittest.main()
