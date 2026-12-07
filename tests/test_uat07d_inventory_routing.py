import unittest

from agent_intent import query_scope
from agent_routing import route_turn


class WorkspaceRoutingTests(unittest.TestCase):
    def test_global_inventory_counts_and_lists_are_distinct(self):
        for prompt in (
            "看看目前的集装箱有几个", "我现在总共有几个集装箱？",
            "How many containers do we have in the workspace?", "统计已导入的集装箱数量",
        ):
            with self.subTest(prompt=prompt):
                route = route_turn(prompt)
                self.assertEqual(route.workspace_intent, "inventory")
                self.assertEqual(route.summary_fields, {"containers"})
                self.assertEqual(route.inventory_output, "count")

        for prompt in ("分别是什么柜号？", "列出当前所有集装箱编号", "Which containers do I have?"):
            with self.subTest(prompt=prompt):
                route = route_turn(prompt)
                self.assertEqual(route.workspace_intent, "inventory")
                self.assertEqual(route.summary_fields, {"containers"})
                self.assertEqual(route.inventory_output, "list")

    def test_source_status_means_current_evidence_not_capability_instructions(self):
        for prompt in (
            "目前有哪些数据源？", "我明明已经导入表格了", "请确认已连接的数据源",
            "Which data sources are active now?", "Check the currently uploaded files.",
        ):
            with self.subTest(prompt=prompt):
                self.assertEqual(route_turn(prompt).workspace_intent, "sources")
        for prompt in ("什么是数据源？", "如何上传数据源？", "Which types of data sources are supported?",
                       "How do I upload a data source?"):
            with self.subTest(prompt=prompt):
                self.assertIsNone(route_turn(prompt).workspace_intent)

    def test_stored_vessel_roster_does_not_route_to_transport(self):
        for prompt in ("我有哪些船舶？", "当前台账有几艘船舶？", "List our vessels.", "How many ships are in the roster?"):
            with self.subTest(prompt=prompt):
                route = route_turn(prompt)
                self.assertEqual(route.workspace_intent, "inventory")
                self.assertEqual(route.summary_fields, {"vessels"})
        self.assertIsNone(route_turn("全球有多少艘船舶？").workspace_intent)

    def test_followup_scope_only_inherits_verified_workspace_inventory(self):
        cases = (
            ("这些柜子现在在哪里？", "inventory_transport"),
            ("Where are these containers now?", "inventory_transport"),
            ("这些柜子里面有哪些商品？", "inventory_products"),
            ("Which products are in these containers?", "inventory_products"),
            ("What are their IDs?", "inventory"),
        )
        for prompt, route in cases:
            with self.subTest(prompt=prompt):
                self.assertEqual(route_turn(prompt, inventory_reference=True).workspace_intent, route)
                self.assertIsNone(route_turn(prompt, inventory_reference=False).workspace_intent)

    def test_whole_workspace_requests_and_concrete_scopes_stay_separate(self):
        self.assertEqual(route_turn("Where are all our containers?").workspace_intent, "inventory_transport")
        self.assertEqual(route_turn("查看全部集装箱里面的商品").workspace_intent, "inventory_products")
        for prompt in ("红石门店有哪些集装箱？", "柜号 ABCU1234567 最新 ETA？",
                       "合同 A-123 的商品？", "全球有多少集装箱？"):
            with self.subTest(prompt=prompt):
                self.assertIsNone(route_turn(prompt, inventory_reference=True).workspace_intent)
        self.assertIsNone(route_turn("这些柜子的下一页", inventory_reference=True,
                                     paging_reference=True).workspace_intent)

    def test_explicit_read_of_saved_rows_never_selects_external_tracking(self):
        raw = "只看台账里记录的这些柜子的 ETA 和运输状态，不要查实时"
        route = route_turn(raw, inventory_reference=True)
        self.assertEqual(route.workspace_intent, "inventory")
        self.assertEqual(route.summary_fields, {"eta", "status"})
        self.assertIsNone(route_turn("OceanPilot 最多能显示几个集装箱？").workspace_intent)

    def test_history_and_schedule_do_not_become_live_tracking(self):
        for prompt in ("这些柜子的历史 ETA", "请看一下这些柜子的船期历史", "这些柜子的船期有什么变化？"):
            with self.subTest(prompt=prompt):
                self.assertNotEqual(route_turn(prompt, inventory_reference=True).workspace_intent,
                                    "inventory_transport")
        self.assertEqual(route_turn("请列出这些柜子关联的船舶位置", inventory_reference=True).workspace_intent,
                         "inventory_transport")

    def test_english_location_has_factual_transport_scope_without_metadata_questions(self):
        self.assertIn("status", query_scope("Where are these containers now?").requested)
        self.assertNotIn("status", query_scope("Where is the container number shown?").requested)
        self.assertNotIn("status", query_scope("Where are containers listed?").requested)


if __name__ == "__main__":
    unittest.main()
