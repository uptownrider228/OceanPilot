"""UAT-001: exercise the actual Agent with scripted model replies and offline domain fixtures."""

from copy import deepcopy
import json
from pathlib import Path
import unittest
from unittest.mock import Mock

from agent_loop import LogisticsAgent
from agent_tools import LogisticsToolSession, ToolIO
from backend_payloads import project_blocks
from llm_client import ModelReply, ToolCall
from llm_config import ModelProfile, ModelRegistry
from safecube_client import ShipmentResponse


NUMBER = "ZZZZ0000000"
LEDGER_NUMBER = "UATC1234567"
STORE = "海湾门店"
CAPTURED_AT = "2026-12-01T09:50:00Z"
FIXTURE = Path(__file__).with_name("fixtures") / f"{NUMBER}.json"


def native(name, arguments):
    return ModelReply(
        calls=(ToolCall(f"uat-{name}", name, json.dumps(arguments, ensure_ascii=False)),),
        finish_reason="tool_calls",
    )


def answer(text):
    return ModelReply(text=text, finish_reason="stop")


def intent(mode, *, general="", followup=False):
    return answer(json.dumps({"mode": mode, "general": general, "followup": followup}))


def direct(text):
    return intent("direct"), answer(json.dumps({"kind": "answer", "text": text}))


def business(*replies, followup=False):
    return intent("business", followup=followup), *replies


def mixed(text, general, *replies, followup=False):
    return intent("mixed", general=general, followup=followup), direct(text)[1], *replies


def create_rows():
    return [
        {"store": STORE, "contract_number": "UAT-001-FIXTURE",
         "sku": f"SKU-TEST-{rank}", "product_name": f"离线商品 {rank}",
         "quantity": rank, "quantity_unit": "CTN", "ledger_container_number": LEDGER_NUMBER}
        for rank in (1, 2)
    ]


class ScriptedProvider:
    """No credentials or network are used by this model double."""

    def __init__(self, *replies):
        self.replies = iter(replies)
        self.sent = []

    def complete(self, messages, tools, *, timeout, **kwargs):
        self.sent.append((deepcopy(messages), deepcopy(tools), kwargs))
        return next(self.replies)

    def close(self):
        pass


class DirectResponseRegressionTests(unittest.TestCase):
    def make_agent(self, *replies):
        provider = ScriptedProvider(*replies)
        reader = Mock(side_effect=create_rows)
        raw = FIXTURE.read_text(encoding="utf-8")
        safecube = Mock(get_shipment=Mock(
            return_value=ShipmentResponse(NUMBER, json.loads(raw), raw, 200, CAPTURED_AT),
        ))
        tool_calls = []

        class TrackedToolSession(LogisticsToolSession):
            def execute(self, name, value=None):
                tool_calls.append((name, value))
                return super().execute(name, value)

        registry = ModelRegistry([
            ModelProfile("fixture", "offline", "offline-model",
                         "https://example.invalid", "offline-uat-key-0001"),
        ], "fixture")
        registry.mark_verified("fixture")
        agent = LogisticsAgent(registry, client_factory=lambda _: provider, capture_evidence=True,
                               tool_factory=lambda: TrackedToolSession(reader=reader, safecube=safecube,
                                   mapping_loader=lambda: {LEDGER_NUMBER.lower(): NUMBER}))
        self.addCleanup(agent.close)
        return agent, provider, reader, safecube.get_shipment, tool_calls

    def check_direct(self, turn, text):
        self.assertEqual(turn.status, "ok")
        self.assertEqual(turn.text, text)
        self.assertEqual(turn.calls, ())
        self.assertEqual(turn.tool_io, ToolIO())
        self.assertEqual(turn.observations, ())
        self.assertEqual([block.type for block in project_blocks(turn)], ["text"])

    def check_concrete_unproven(self, turn, bad_text):
        self.assertNotEqual(turn.status, "ok")
        self.assertNotIn(bad_text, turn.text)
        self.assertEqual(turn.tool_io, ToolIO())
        self.assertEqual(turn.observations, ())
        self.assertEqual([block.type for block in project_blocks(turn)], ["text"])

    def test_six_turns_produce_direct_text_ledger_rows_and_grounded_map(self):
        intro = "Hi! I'm doing well and ready to help."
        identity = "我是 OceanPilot，你的国际海运助手。"
        definition = "ETA 指预计到达时间；ETD 指预计离开时间。"
        thanks = "不客气，随时可以继续问我。"
        agent, wire, reader, safecube, executions = self.make_agent(
            *direct(intro),
            *direct(identity),
            *direct(definition),
            *business(native("track_store_shipments", {"store": STORE}), answer("模型草稿中的虚构船名。")),
            *business(native("query_by_store", {"store": STORE}), answer("模型草稿中的虚构货物。"), followup=True),
            *direct(thanks),
        )

        for prompt, text in [
            ("Hi, how are you doing?", intro),
            ("你是谁？", identity),
            ("ETA 和 ETD 有什么区别？", definition),
        ]:
            with self.subTest(prompt=prompt):
                self.check_direct(agent.ask(prompt), text)
        reader.assert_not_called()
        safecube.assert_not_called()
        self.assertEqual(len(wire.sent), 6)
        self.assertTrue(all(not schemas for _, schemas, _ in wire.sent))

        tracked = agent.ask(f"帮我查一下{STORE}的集装箱现在在哪里。")
        self.assertEqual(tracked.status, "ok")
        self.assertIn("Sandbox", tracked.text)
        self.assertNotIn("虚构船名", tracked.text)
        self.assertEqual(tracked.tool_io, ToolIO(feishu_reads=1, safecube_requests=1))
        blocks = project_blocks(tracked)
        self.assertIn("container", {block.type for block in blocks})
        self.assertIn("timeline", {block.type for block in blocks})
        map_block = next(block for block in blocks if block.type == "ais")
        self.assertTrue(map_block.provenance.simulated)
        self.assertEqual(map_block.ais_position.source, "safecube_ais")
        self.assertEqual(map_block.container_position.source, "carrier_shipment")
        self.assertGreater(len(map_block.route_segments), 0)

        before_followup = len(wire.sent)
        cargo = agent.ask("这个柜子里面有哪些商品？")
        self.assertEqual(cargo.status, "ok")
        self.assertEqual(cargo.tool_io, ToolIO(feishu_reads=1, safecube_requests=0))
        self.assertIn("SKU-TEST-1", cargo.text)
        self.assertNotIn("虚构货物", cargo.text)
        cargo_blocks = project_blocks(cargo)
        products = next(block for block in cargo_blocks if block.type == "products")
        self.assertEqual([row.sku for row in products.rows], ["SKU-TEST-1", "SKU-TEST-2"])
        self.assertTrue(any(STORE in json.dumps(messages, ensure_ascii=False)
                            for messages, schemas, _ in wire.sent[before_followup:] if schemas))
        self.check_direct(agent.ask("好的，谢谢你。"), thanks)

        self.assertEqual(executions, [("track_store_shipments", STORE), ("query_by_store", STORE)])
        self.assertEqual(reader.call_count, 2)
        safecube.assert_called_once_with(NUMBER)

    def test_non_business_knowledge_keeps_no_tool_boundary_with_logistics_wording(self):
        cases = [
            ("What do vessel voyage numbers identify?", "They identify voyages, not the vessel itself."),
            ("40HQ 和 40GP 有什么区别？", "40HQ 比 40GP 更高，有更多内部装载空间。"),
            ("美国 FDA 是什么？", "FDA 是美国食品药品监督管理局。"),
            ("SAP ERP 和 Oracle ERP 有什么区别？", "它们是不同厂商的 ERP 产品生态，选型要结合业务。"),
        ]
        agent, _, reader, safecube, executions = self.make_agent(
            *(entry for _, text in cases for entry in direct(text)),
        )
        for prompt, text in cases:
            with self.subTest(prompt=prompt):
                self.check_direct(agent.ask(prompt), text)
        self.assertEqual(executions, [])
        reader.assert_not_called()
        safecube.assert_not_called()

    def test_industry_conversation_uses_limited_general_context(self):
        primer = "Demurrage is charged for keeping the container at the terminal beyond the free period."
        followup = "Detention concerns keeping the equipment outside the terminal beyond the free period."
        agent, wire, reader, safecube, _ = self.make_agent(*direct(primer), *direct(followup))
        self.check_direct(agent.ask("How does demurrage work?"), primer)
        history_start = len(wire.sent)
        self.check_direct(agent.ask("How is that different from detention?"), followup)
        sent_later = [message for messages, _, _ in wire.sent[history_start:] for message in messages]
        self.assertIn("How does demurrage work?", json.dumps(sent_later))
        self.assertIn(primer, json.dumps(sent_later))
        reader.assert_not_called()
        safecube.assert_not_called()

    def test_direct_chat_does_not_overwrite_last_verified_business_anchor(self):
        agent, wire, reader, safecube, executions = self.make_agent(
            *business(native("query_by_store", {"store": STORE}), answer("Discarded tool-mode draft.")),
            *direct("You’re welcome!"),
            *business(native("query_by_store", {"store": STORE}), answer("Discarded tool-mode draft."), followup=True),
        )
        tracked = agent.ask(f"请列出{STORE}的商品明细。")
        self.assertEqual(tracked.status, "ok")
        self.check_direct(agent.ask("Thanks, friend."), "You’re welcome!")
        start = len(wire.sent)
        cargo = agent.ask("那家门店的商品再列一下。")
        self.assertEqual(cargo.status, "ok")
        self.assertEqual(executions, [("query_by_store", STORE), ("query_by_store", STORE)])
        self.assertTrue(any(STORE in json.dumps(messages, ensure_ascii=False)
                            for messages, tools, _ in wire.sent[start:] if tools))
        self.assertEqual(reader.call_count, 2)
        safecube.assert_not_called()

    def test_concrete_response_without_tool_evidence_drops_model_claims(self):
        forged = "2089-06-21 arrival on model-invented ship PSEUDO V."
        agent, _, reader, safecube, executions = self.make_agent(
            *business(answer(forged), answer(forged)),
        )
        turn = agent.ask(f"Please check the current ETA of container {NUMBER}.")
        self.check_concrete_unproven(turn, "2089-06-21")
        self.assertNotIn("PSEUDO V", turn.text)
        self.assertEqual(executions, [])
        reader.assert_not_called()
        safecube.assert_not_called()

    def test_mixed_question_displays_general_explanation_and_grounded_eta(self):
        primer = "ETA is an estimate, not a guarantee."
        agent, _, reader, safecube, executions = self.make_agent(
            *mixed(primer, "What does ETA mean",
                   native("get_eta", {"container_number": NUMBER}), answer("ETA 2099-01-01 is only a model draft.")),
        )
        turn = agent.ask(f"What does ETA mean, and what is the current ETA for container {NUMBER}?")
        self.assertEqual(turn.status, "ok")
        self.assertIn(primer, turn.text)
        self.assertIn("Sandbox", turn.text)
        self.assertNotIn("2099-01-01", turn.text)
        self.assertEqual(executions, [("get_eta", NUMBER)])
        self.assertEqual(turn.tool_io, ToolIO(feishu_reads=0, safecube_requests=1))
        blocks = project_blocks(turn)
        self.assertTrue(any(block.type == "container" and block.provenance.simulated for block in blocks))
        reader.assert_not_called()
        safecube.assert_called_once_with(NUMBER)

    def test_mixed_question_retains_explanation_when_tracking_evidence_is_missing(self):
        primer = "ETA is an estimate, not a guarantee."
        forged = "It will definitely arrive by 2099-01-01."
        agent, _, reader, safecube, executions = self.make_agent(
            *mixed(primer, "What does ETA mean", answer(forged), answer(forged)),
        )
        turn = agent.ask(f"What does ETA mean, and can you look up this container's current ETA: {NUMBER}?")
        self.assertIn(primer, turn.text)
        self.assertEqual(turn.status, "partial")
        self.assertNotIn("2099-01-01", turn.text)
        self.assertEqual(turn.observations, ())
        self.assertEqual(turn.tool_io, ToolIO())
        self.assertEqual([block.type for block in project_blocks(turn)], ["text"])
        self.assertEqual(executions, [])
        reader.assert_not_called()
        safecube.assert_not_called()


    def test_mixed_ledger_lookup_not_promoted_to_transport_by_technical_explanation(self):
        primer = "ETA 是对预计到达时间的估计。"
        definition_question = "ETA 是什么"
        agent, wire, reader, safecube, executions = self.make_agent(
            *mixed(primer, definition_question,
                   native("query_by_store", {"store": STORE}), answer("商品草稿。")),
        )
        turn = agent.ask(f"{definition_question}？再帮我列出{STORE}的商品。")
        self.assertEqual(turn.status, "ok")
        self.assertIn(primer, turn.text)
        self.assertIn("SKU-TEST-1", turn.text)
        self.assertEqual(turn.tool_io, ToolIO(feishu_reads=1, safecube_requests=0))
        self.assertEqual(executions, [("query_by_store", STORE)])
        for messages, schemas, _ in wire.sent:
            if schemas:
                self.assertTrue(all(not t["function"]["name"].startswith("track_") for t in schemas))
                self.assertFalse(any(definition_question in (m.get("content") or "")
                                     for m in messages if m["role"] == "user"))
        reader.assert_called_once_with()
        safecube.assert_not_called()

    def test_malformed_intent_never_unlocks_unverified_business_draft(self):
        agent, wire, reader, safecube, _ = self.make_agent(answer("not-a-usable-intent"))
        turn = agent.ask(f"Please track the current ETA for container {NUMBER}.")
        self.check_concrete_unproven(turn, "2098-04-02")
        self.assertEqual(turn.status, "llm_error")
        self.assertEqual([schemas for _, schemas, _ in wire.sent], [[]])
        reader.assert_not_called()
        safecube.assert_not_called()

    def test_short_prose_reply_gets_one_format_only_repair_without_tools(self):
        prior = "Use the previous term only as conversational context."
        raw = "Unexpected raw prose"
        safe = "You're welcome."
        agent, wire, reader, safecube, _ = self.make_agent(
            *direct(prior),
            intent("direct"), answer(raw), direct(safe)[1],
        )
        self.check_direct(agent.ask("How does freight work?"), prior)
        turn = agent.ask("That helps.")
        self.check_direct(turn, safe)
        self.assertEqual(turn.llm_requests, 3)
        for messages, schemas, _ in wire.sent[-3:]:
            payload = json.loads(messages[-1]["content"])
            self.assertEqual(payload["text"], "That helps.")
            self.assertEqual(payload["general_dialogue"][0]["answer"], prior)
            self.assertEqual(schemas, [])
            self.assertFalse(any(message["role"] == "assistant" for message in messages))
            self.assertNotIn(raw, json.dumps(messages))
        reader.assert_not_called()
        safecube.assert_not_called()

    def test_unstructured_reply_after_repair_is_never_rendered(self):
        unverified = "The business ETA I made up is tomorrow."
        agent, wire, reader, safecube, _ = self.make_agent(
            intent("direct"), answer(unverified), answer(unverified),
        )
        turn = agent.ask("What is the definition of ETA?")
        self.assertEqual(turn.status, "llm_error")
        self.assertNotIn(unverified, turn.text)
        self.assertEqual(len(wire.sent), 3)
        self.assertTrue(all(not schemas for _, schemas, _ in wire.sent))
        reader.assert_not_called()
        safecube.assert_not_called()

    def test_direct_answer_provider_cannot_inject_a_business_tool_frame(self):
        agent, _, reader, safecube, _ = self.make_agent(
            intent("direct"),
            native("get_eta", {"container_number": NUMBER}),
        )
        turn = agent.ask("Explain the difference between gross weight and net weight.")
        self.assertEqual(turn.status, "llm_error")
        self.assertEqual(turn.tool_io, ToolIO())
        self.assertEqual(turn.observations, ())
        reader.assert_not_called()
        safecube.assert_not_called()

    def test_direct_context_does_not_copy_raw_business_tool_facts(self):
        agent, wire, reader, safecube, _ = self.make_agent(
            *business(native("query_by_store", {"store": STORE}), answer("Discarded tool-mode draft.")),
            *direct("可以把 ETD 理解为预计离开时间。"),
        )
        self.assertEqual(agent.ask(f"请列出{STORE}的商品明细。").status, "ok")
        before = len(wire.sent)
        self.check_direct(agent.ask("ETD 是什么？"), "可以把 ETD 理解为预计离开时间。")
        final_calls = wire.sent[before:]
        self.assertEqual(len(final_calls), 2)
        for messages, tools, _ in final_calls:
            self.assertEqual(tools, [])
            text = json.dumps(messages, ensure_ascii=False)
            self.assertNotIn("SKU-TEST-1", text)
            self.assertNotIn("离线商品 1", text)
        reader.assert_called_once_with()
        safecube.assert_not_called()


    def test_personal_unscoped_lookup_is_not_replaced_with_the_shared_ledger(self):
        agent, wire, reader, safecube, executions = self.make_agent(intent("personal"))
        turn = agent.ask("我负责的集装箱有没有发生船期变化？")
        self.assertEqual(turn.status, "personal_scope_required")
        self.assertIn("Monitoring", turn.text)
        self.assertEqual(turn.tool_io, ToolIO())
        self.assertEqual(turn.observations, ())
        self.assertEqual(executions, [])
        self.assertEqual([schemas for _, schemas, _ in wire.sent], [[]])
        reader.assert_not_called()
        safecube.assert_not_called()

    def test_direct_model_cannot_treat_needs_lookup_as_a_user_answer(self):
        forged = "Private current arrival is 2097-08-15."
        agent, wire, reader, safecube, _ = self.make_agent(
            intent("direct"),
            answer(json.dumps({"kind": "needs_lookup", "text": ""})),
            answer(forged), answer(forged),
        )
        turn = agent.ask(f"Please look up the current ETA of container {NUMBER}.")
        self.check_concrete_unproven(turn, "2097-08-15")
        self.assertEqual([schemas for _, schemas, _ in wire.sent[:2]], [[], []])
        self.assertTrue(any(schemas for _, schemas, _ in wire.sent[2:]))
        reader.assert_not_called()
        safecube.assert_not_called()


if __name__ == "__main__":
    unittest.main()
