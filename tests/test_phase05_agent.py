"""Phase 05 integration with existing Agent and captured Sandbox fixtures; no live calls."""

from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from agent_answer import render_answer
from agent_intent import history_only_request, query_scope
from agent_fixtures import preclassified_business
from agent_loop import LogisticsAgent
from agent_tools import ETA_HISTORY_TOOL, SCHEDULE_TOOL, VESSEL_TOOL, LogisticsToolSession, validate_tool_call
from llm_client import ModelReply, ToolCall
from llm_config import ModelProfile, ModelRegistry
from safecube_client import SafecubeError, ShipmentResponse
from schedule_monitor import EtaHistory


NUMBER = "ZZZZ0000000"
FIXTURE = Path(__file__).with_name("fixtures") / (NUMBER + ".json")


def response():
    raw = FIXTURE.read_text()
    return ShipmentResponse(NUMBER, json.loads(raw), raw, 200, datetime.now(timezone.utc).isoformat())


class Phase05AgentTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "eta-history.json"
        self.history = EtaHistory(self.path)
        self.external = Mock(get_shipment=Mock(side_effect=lambda _: response()))
        self.reader = Mock(side_effect=AssertionError("direct Sandbox should not read the ledger"))

    def session(self):
        return LogisticsToolSession(safecube=self.external, reader=self.reader, history=self.history)

    def test_one_live_snapshot_for_vessel_eta_comparison_and_one_record(self):
        session = self.session()
        vessel = session.execute(VESSEL_TOOL, NUMBER)
        eta = session.execute("get_eta", NUMBER)
        schedule = session.execute(SCHEDULE_TOOL, NUMBER)
        history = session.execute(ETA_HISTORY_TOOL, NUMBER)
        self.external.get_shipment.assert_called_once_with(NUMBER)
        self.assertEqual(session.stats().safecube_requests, 1)
        self.assertEqual(session.stats().feishu_reads, 0)
        self.assertEqual(vessel["vessel"]["mmsi"], "636023397")
        self.assertNotEqual(vessel["ais_position"], vessel["container_position"])
        self.assertNotIn("route_segments", vessel)  # large geometry stays in the business layer
        self.assertEqual(vessel["route_segment_count"], 2)
        self.assertTrue(vessel["eta_history_saved"])
        self.assertEqual(history["observation_count"], 1)
        self.assertEqual(schedule["comparison"]["status"], "insufficient_history")
        self.assertEqual(eta["eta"]["time"], history["latest"]["eta"]["time"])

    def test_failed_current_fetch_cannot_replace_eta_with_old_value(self):
        self.session().execute("get_eta", NUMBER)
        self.external.get_shipment.side_effect = SafecubeError("provider", "sanitized", http_status=503)
        session = self.session()
        changed = session.execute(SCHEDULE_TOOL, NUMBER)
        archived = session.execute(ETA_HISTORY_TOOL, NUMBER)
        self.assertEqual(changed["data_status"], "current_fetch_failed")
        self.assertIsNone(archived["latest"]["eta"])
        self.assertEqual(archived["comparison"]["reason"], "latest_query_failed")
        self.assertEqual(archived["observation_count"], 2)
        self.assertEqual(session.stats().safecube_requests, 1)
        shown = render_answer("船期有变吗", [(SCHEDULE_TOOL, {"container_number": NUMBER}, changed)],
                              scope=query_scope("船期有变吗"))
        self.assertIn("没有新 ETA", shown)
        self.assertNotIn(archived["previous"]["eta"]["time"], shown)

    def test_corrupt_history_does_not_destroy_position_or_original_file(self):
        self.path.write_text("invalid json")
        session = self.session()
        vessel = session.execute(VESSEL_TOOL, NUMBER)
        self.assertEqual(vessel["data_status"], "ok")
        self.assertFalse(vessel["eta_history_saved"])
        self.assertEqual(session.execute(SCHEDULE_TOOL, NUMBER)["error"], "eta_history_failed")
        self.assertEqual(self.path.read_text(), "invalid json")

    def test_history_only_intent_does_not_expose_or_execute_live_tools(self):
        self.session().execute("get_eta", NUMBER)
        self.external.reset_mock()
        history_prompt = f"只读取 {NUMBER} 的本地历史 ETA，不要刷新。"
        self.assertTrue(history_only_request(history_prompt, query_scope(history_prompt)))
        live_prompt = f"比较 {NUMBER} 的历史 ETA 与最新 ETA"
        self.assertFalse(history_only_request(live_prompt, query_scope(live_prompt)))
        args = json.dumps({"container_number": NUMBER})
        replies = iter([ModelReply(calls=(ToolCall("bad", SCHEDULE_TOOL, args), ToolCall("local", ETA_HISTORY_TOOL, args))),
                        ModelReply("用这次工具结果回答。")])
        wires = []

        class Client:
            def complete(self, messages, tools, *, timeout):
                wires.append(deepcopy(tools))
                return next(replies)

            def close(self):
                pass

        registry = ModelRegistry([ModelProfile("test", "fixture", "model", "https://example.invalid", "synthetic-test-key")],
                                 "test")
        registry.mark_verified("test")
        agent = LogisticsAgent(registry, tool_factory=self.session, client_factory=lambda _: Client(),
                               intent_resolver=preclassified_business)
        self.addCleanup(agent.close)
        answer = agent.ask(history_prompt)
        self.assertEqual([x["function"]["name"] for x in wires[0]], [ETA_HISTORY_TOOL])
        self.assertEqual(answer.calls[0].status, "out_of_scope")
        self.assertIn("本地 ETA 历史（未刷新）", answer.text)
        self.assertIn("Sandbox", answer.text)
        self.external.get_shipment.assert_not_called()

    def test_schedule_and_vessel_arguments_and_exact_delta_rendering(self):
        for name in (VESSEL_TOOL, SCHEDULE_TOOL, ETA_HISTORY_TOOL):
            self.assertEqual(validate_tool_call(name, '{"container_number":"ZZZZ0000000"}'), (NUMBER, None))
            self.assertEqual(validate_tool_call(name, '{"imo":"636023397"}')[1], "invalid_arguments")
        result = {"data_status": "ok", "simulated": True, "history": [{}],
                  "comparison": {"status": "earlier", "delta_microseconds": -5_401_500_000}}
        rendered = render_answer("船期变化", [(SCHEDULE_TOOL, {"container_number": NUMBER}, result)],
                                 scope=query_scope("船期变化"))
        self.assertIn("提前 1h 30m 1.5s", rendered)
        self.assertIn("Sandbox", rendered)
