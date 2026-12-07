"""Phase 04 第二轮 UAT：走完整 Runtime，使用离线模型回复与只读台账替身。"""

from copy import deepcopy
import json
import re
import unittest
from unittest.mock import Mock

from agent_fixtures import preclassified_business
from agent_loop import LogisticsAgent
from agent_routing import ground_store_argument, route_turn
from agent_tools import LogisticsToolSession
from llm_client import ModelReply, ToolCall
from llm_config import ModelProfile, ModelRegistry


BLUE, RED, UNKNOWN = "蓝湾门店", "红石门店", "西雅图门店"
CONTRACT_BLUE, CONTRACT_RED = "UAT2-OLDER-CONTRACT-77", "UAT2-CURRENT-CONTRACT-88"
BOX_BLUE, BOX_RED = "ZZZZ0000000", "ZZZZ100000"


def records():
    return [
        {
            "store": store, "contract_number": contract, "ledger_container_number": box,
            "sku": f"U2-{code}-{rank:03}", "product_name": f"第{rank}行商品 {code}",
            "quantity": rank, "quantity_unit": "CTN",
        }
        for store, contract, box, code in (
            (BLUE, CONTRACT_BLUE, BOX_BLUE, "A"), (RED, CONTRACT_RED, BOX_RED, "B"),
        )
        for rank in range(1, 31)
    ]


def call(name, args, *, id=None):
    return ToolCall(id or name, name, json.dumps(args, ensure_ascii=False))


def reply(*calls):
    return ModelReply(calls=calls, finish_reason="tool_calls")


def done():
    return ModelReply("模型草稿：69 个门店；示例 SKU U2-X-999。", finish_reason="stop")


class ScriptedProvider:
    def __init__(self, replies):
        self._replies = iter(replies)
        self.sent = []

    def complete(self, messages, schemas, *, timeout, **kwargs):
        self.sent.append((deepcopy(messages), deepcopy(schemas)))
        return next(self._replies)

    def close(self):
        pass


class UAT2RoutingTests(unittest.TestCase):
    def agent(self, *replies):
        wire = ScriptedProvider(replies)
        reader = Mock(side_effect=records)
        safecube = Mock(get_shipment=Mock(side_effect=AssertionError("不应访问外部运输工具")))
        executions = []

        class RecordedSession(LogisticsToolSession):
            def execute(self, name, value=None):
                executions.append((name, value))
                return super().execute(name, value)

        registry = ModelRegistry([
            ModelProfile("fixture", "offline", "offline-model", "https://example.invalid", "offline-secret-key"),
        ], "fixture")
        registry.mark_verified("fixture")
        agent = LogisticsAgent(
            registry, client_factory=lambda _: wire, intent_resolver=preclassified_business,
            tool_factory=lambda: RecordedSession(reader=reader, safecube=safecube),
        )
        self.addCleanup(agent.close)
        return agent, wire, reader, safecube, executions

    def given_store(self, name):
        return reply(call("query_by_store", {"store": name}))

    def assert_skus(self, turn, code, start, stop):
        self.assertEqual(
            re.findall(r"\bU2-[A-Z]-\d{3}\b", turn.text),
            [f"U2-{code}-{index:03}" for index in range(start, stop + 1)],
        )

    def test_requested_item_count_survives_real_tool_and_grounded_renderer(self):
        for count, spoken in ((3, "3"), (5, "五"), (10, "10")):
            with self.subTest(count=count):
                agent, _, reader, external, executions = self.agent(self.given_store(RED), done())
                result = agent.ask(f"列出{RED}的前{spoken}个商品明细，附 SKU 和数量。")
                self.assertEqual(result.status, "ok")
                self.assert_skus(result, "B", 1, count)
                self.assertIn("30", result.text)
                self.assertEqual(executions, [("query_by_store", RED)])
                self.assertEqual(result.tool_io.feishu_reads, 1)
                self.assertEqual(result.tool_io.safecube_requests, 0)
                reader.assert_called_once_with()
                external.get_shipment.assert_not_called()

    def test_aggregate_uses_scope_instead_of_exact_prompt_or_any_count_word(self):
        for prompt in ("请问台账里有多少家海外门店", "这份台账有哪些门店",
                       "现在记录里的海外门店有几家", "请统计出运台账里的目的地门店数量",
                       "台账有哪几家店", "继续统计台账里有几家门店",
                       "我需要门店数量"):
            with self.subTest(prompt=prompt):
                route = route_turn(prompt)
                self.assertEqual(route.mode, "global_summary")
                self.assertIn("stores", route.summary_fields)
        self.assertNotEqual(route_turn("列商品名称、SKU 和数量").mode, "global_summary")
        self.assertNotEqual(route_turn("红石门店有几个柜号").mode, "global_summary")
        self.assertEqual(route_turn("这些柜子里有哪些商品").mode, "followup")

    def test_store_suffix_only_restored_from_exact_user_literal_or_verified_anchor(self):
        self.assertEqual(ground_store_argument("请给我红石门店的前五行商品。", "红石"), RED)
        self.assertEqual(ground_store_argument("请给我北红石门店的商品。", "红石"), "红石")
        self.assertEqual(ground_store_argument("请查询红石商品。", "红石"), "红石")
        self.assertEqual(ground_store_argument("这些商品的下一页", "红石", (
            {"arguments": {"store": RED}},
        )), RED)
        self.assertEqual(ground_store_argument("这些商品的下一页", "蓝湾", (
            {"arguments": {"store": RED}},
        )), "蓝湾")
        agent, _, reader, external, executions = self.agent(
            self.given_store("红石"), done(), self.given_store("红石"), done(),
        )
        first = agent.ask("请给我红石门店的前五行商品明细。")
        second = agent.ask("下一页")
        self.assert_skus(first, "B", 1, 5)
        self.assert_skus(second, "B", 6, 10)
        self.assertEqual(executions, [("query_by_store", RED), ("query_by_store", RED)])
        self.assertEqual(reader.call_count, 2)
        external.get_shipment.assert_not_called()

    def test_aggregate_detaches_old_identifiers_and_blocks_object_lookup(self):
        agent, wire, reader, external, executions = self.agent(
            reply(call("query_by_contract", {"contract": CONTRACT_BLUE})), done(),
            self.given_store(UNKNOWN), done(),
            reply(call("query_by_store", {"store": UNKNOWN}), call("get_ledger_summary", {})), done(),
        )
        self.assertEqual(agent.ask(f"查合同 {CONTRACT_BLUE} 的商品。").status, "ok")
        agent.ask(f"查询{UNKNOWN}的商品明细。")
        start = len(wire.sent)
        result = agent.ask("台账里有几个海外门店？它们分别叫什么？")
        first_messages, first_schema = wire.sent[start]
        wire_text = json.dumps(first_messages, ensure_ascii=False)
        for previous in (CONTRACT_BLUE, BOX_BLUE, UNKNOWN):
            self.assertNotIn(previous, wire_text)
        self.assertEqual([t["function"]["name"] for t in first_schema], ["get_ledger_summary"])
        self.assertEqual(result.status, "ok")
        self.assertIn(BLUE, result.text)
        self.assertIn(RED, result.text)
        self.assertNotIn(UNKNOWN, result.text)
        self.assertNotIn("69", result.text)
        self.assertEqual(executions, [
            ("query_by_contract", CONTRACT_BLUE), ("query_by_store", UNKNOWN), ("get_ledger_summary", None),
        ])
        self.assertEqual(reader.call_count, 3)
        external.get_shipment.assert_not_called()

    def test_named_query_detaches_history_but_real_followup_gets_only_latest_reference(self):
        agent, wire, _, external, executions = self.agent(
            self.given_store(BLUE), done(),
            self.given_store(RED), done(),
            self.given_store(RED), done(),
        )
        self.assertEqual(agent.ask(f"查看{BLUE}的商品。").status, "ok")
        outside_start = len(wire.sent)
        self.assertEqual(agent.ask(f"请查一下{RED}的台账商品。").status, "ok")
        outside_text = json.dumps(wire.sent[outside_start][0], ensure_ascii=False)
        self.assertNotIn(BLUE, outside_text)
        self.assertNotIn(BOX_BLUE, outside_text)
        reference_start = len(wire.sent)
        result = agent.ask("这些柜子里有哪些商品？")
        self.assertEqual(result.status, "ok")
        reference_payload = json.dumps(wire.sent[reference_start][0], ensure_ascii=False)
        self.assertTrue(RED in reference_payload or BOX_RED in reference_payload)
        self.assertNotIn(BLUE, reference_payload)
        self.assertNotIn(BOX_BLUE, reference_payload)
        self.assertEqual(executions[-1], ("query_by_store", RED))
        self.assertNotIn(BLUE, result.text)
        external.get_shipment.assert_not_called()

    def test_store_container_listing_does_not_expose_or_dispatch_tracking(self):
        agent, wire, _, external, executions = self.agent(
            reply(call("track_store_shipments", {"store": BLUE}), call("query_by_store", {"store": BLUE})), done(),
        )
        result = agent.ask(f"{BLUE}有哪些集装箱？请只列柜号。")
        self.assertEqual(result.status, "ok")
        self.assertIn(BOX_BLUE, result.text)
        self.assertNotIn("Safecube", result.text)
        self.assertFalse(any(t["function"]["name"].startswith("track_") for t in wire.sent[0][1]))
        self.assertEqual(executions, [("query_by_store", BLUE)])
        self.assertEqual(result.tool_io.safecube_requests, 0)
        external.get_shipment.assert_not_called()

    def test_page_advance_preserves_same_object_and_does_not_show_previous_rows(self):
        agent, _, reader, external, executions = self.agent(
            self.given_store(RED), done(),
            reply(call("query_by_store", {"store": BLUE}, id="wrong-page"),
                  call("query_by_store", {"store": RED}, id="right-page")), done(),
        )
        first = agent.ask(f"请给我{RED}前 5 条商品明细。")
        second = agent.ask("下一页")
        self.assertEqual(first.status, "ok")
        self.assertEqual(second.status, "ok")
        self.assert_skus(first, "B", 1, 5)
        self.assert_skus(second, "B", 6, 10)
        self.assertEqual(executions, [("query_by_store", RED), ("query_by_store", RED)])
        self.assertEqual(reader.call_count, 2)
        external.get_shipment.assert_not_called()

    def test_overlong_count_reports_bounded_page_and_remaining_rows(self):
        agent, _, _, _, _ = self.agent(self.given_store(RED), done())
        result = agent.ask(f"列出{RED}的前 25 行商品明细。")
        self.assertEqual(result.status, "ok")
        self.assert_skus(result, "B", 1, 18)
        self.assertIn("下一页", result.text)
        self.assertIn("30", result.text)

    def test_explicit_other_store_on_page_request_never_reuses_old_store(self):
        agent, wire, _, external, executions = self.agent(
            self.given_store(RED), done(),
            self.given_store(BLUE), done(),
        )
        agent.ask(f"请给我{RED}前 5 条商品明细。")
        start = len(wire.sent)
        result = agent.ask(f"请查{BLUE}第 2 页商品明细，每页 4 条。")
        self.assertEqual(result.status, "ok")
        self.assert_skus(result, "A", 5, 8)
        self.assertNotIn(RED, json.dumps(wire.sent[start][0], ensure_ascii=False))
        self.assertEqual(executions, [("query_by_store", RED), ("query_by_store", BLUE)])
        external.get_shipment.assert_not_called()

    def test_global_distinct_sku_count_works_in_english(self):
        agent, wire, _, external, executions = self.agent(reply(call("get_ledger_summary", {})), done())
        result = agent.ask("How many distinct SKUs are recorded in the ledger?")
        self.assertEqual(result.status, "ok")
        self.assertRegex(result.text, r"\b60\b")
        self.assertEqual([t["function"]["name"] for t in wire.sent[0][1]], ["get_ledger_summary"])
        self.assertEqual(executions, [("get_ledger_summary", None)])
        external.get_shipment.assert_not_called()

    def test_global_result_does_not_keep_older_item_cursor(self):
        agent, wire, reader, external, executions = self.agent(
            self.given_store(RED), done(),
            reply(call("get_ledger_summary", {})), done(),
            done(), done(),
        )
        agent.ask(f"请给我{RED}前 5 条商品明细。")
        self.assertEqual(agent.ask("整个台账有几个门店？").status, "ok")
        start = len(wire.sent)
        result = agent.ask("下一页")
        self.assertNotIn(RED, result.text)
        self.assertEqual(result.tool_io.feishu_reads, 0)
        for messages, _ in wire.sent[start:]:
            self.assertNotIn(RED, json.dumps(messages, ensure_ascii=False))
        self.assertEqual(executions, [("query_by_store", RED), ("get_ledger_summary", None)])
        self.assertEqual(reader.call_count, 2)
        external.get_shipment.assert_not_called()


if __name__ == "__main__":
    unittest.main()
