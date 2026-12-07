"""HTTP 响应投影测试：只用现有真实沙盒样本或明确的本地替身，零网络。"""

from dataclasses import replace
import json
from pathlib import Path
import unittest
from unittest.mock import Mock

from pydantic import TypeAdapter

from agent_fixtures import preclassified_business
from agent_loop import GroundedObservation, LogisticsAgent, TurnResult
from agent_tools import LogisticsToolSession, ToolIO
from backend_payloads import ResponseBlock, project_blocks
from llm_client import ModelReply, ToolCall
from llm_config import ModelProfile, ModelRegistry
from safecube_client import ShipmentResponse


_A = "ZZZZ0000000"
_FETCH = "2026-11-30T16:00:00+00:00"
_FIXTURE = Path(__file__).with_name("fixtures") / (_A + ".json")


def view(*observations, **kwargs):
    return TurnResult(text="可信文本", model_id="fixture-model", status="ok", elapsed_ms=10, calls=(),
                      usage=None, llm_requests=1, tool_io=ToolIO(), observations=observations, **kwargs)


def as_json(turn):
    return TypeAdapter(list[ResponseBlock]).dump_python(project_blocks(turn), mode="json")


def lookup_observation():
    rows = [{"sku": "000900017", "product_name": "样品 sk-example-secret-123456",
             "quantity": i, "quantity_unit": "箱", "ledger_container_number": _A,
             "private_field": "must-not-export"} for i in range(18)]
    return GroundedObservation("query_by_store", {"store": "测试门店"}, {
        "source": "Feishu Sheets", "data_status": "ok", "matched_item_rows": 84,
        "containers": [_A], "item_offset": 0, "items": rows,
    }, {"ledger_fetched_at": _FETCH})


class PayloadProjectionTests(unittest.TestCase):
    def test_typed_discriminator_and_plain_text(self):
        schema = TypeAdapter(ResponseBlock).json_schema()
        self.assertEqual(schema["discriminator"]["propertyName"], "type")
        self.assertSetEqual(set(schema["discriminator"]["mapping"]),
                            {"text", "products", "container", "timeline", "ais", "eta_history", "ledger_summary",
                             "records", "conflicts"})
        self.assertEqual(as_json(view()), [{"type": "text", "text": "可信文本"}])

    def test_products_preserve_page_zeros_numbers_and_ledger_provenance(self):
        data = as_json(view(lookup_observation(), item_offset=5, item_limit=5))
        self.assertEqual([x["type"] for x in data], ["text", "products", "container"])
        table = data[1]
        self.assertEqual((table["matched_rows"], table["offset"], table["next_offset"], table["truncated"]),
                         (84, 5, 10, True))
        self.assertEqual([row["quantity"] for row in table["rows"]], list(range(5, 10)))
        self.assertEqual(table["rows"][0]["sku"], "000900017")
        self.assertEqual(table["rows"][0]["product_name"], "样品 [redacted]")
        self.assertNotIn("private_field", table["rows"][0])
        self.assertEqual(table["provenance"], {"source": "Feishu Sheets", "environment": "ledger", "simulated": False,
                                               "fetched_at": _FETCH, "data_updated_at": None})
        self.assertEqual([x["type"] for x in as_json(view(lookup_observation(), cabinet_only=True))],
                         ["text", "container"])

    def test_ignores_unknown_tool_and_does_not_mine_text_for_positions(self):
        fake = GroundedObservation("invented_tool", {}, {"data_status": "ok", "simulated": True,
            "ais_position": {"latitude": 32, "longitude": 118}}, {})
        blocks = as_json(replace(view(fake), text="语言模型声称坐标 (80, 160)"))
        self.assertEqual([b["type"] for b in blocks], ["text"])

    def test_rejects_invalid_ais_position_keeps_reference_gaps_and_position_source(self):
        def point(lat, lng, source):
            return {"latitude": lat, "longitude": lng, "source": source, "updated_at": "2026-11-30T13:39:43Z"}

        evidence = GroundedObservation("track_associated_vessel", {"container_number": _A}, {
            "data_status": "ok", "simulated": True, "sandbox_query_number": _A, "ais_status": "OK",
            "ais_position": point(91, 3, "safecube_ais"), "container_position": point(25, -51, "carrier_shipment"),
        }, {"shipments": {_A: {"fetched_at": _FETCH, "route_segments": [{
            "route_type": "SEA", "path": [point(10, -176, "safecube_shipment_route"),
                                            point(True, 185, "safecube_shipment_route"),
                                            point(11, 178, "safecube_shipment_route")]}]}}})
        block = next(b for b in as_json(view(evidence)) if b["type"] == "ais")
        self.assertIsNone(block["ais_position"])
        self.assertEqual(block["container_position"]["source"], "carrier_shipment")
        self.assertEqual(block["route_kind"], "reference_shipment_route")
        self.assertEqual([p and p["longitude"] for p in block["route_segments"][0]["path"]], [-176, None, 178])
        self.assertEqual(block["provenance"]["fetched_at"], _FETCH)
        self.assertTrue(block["provenance"]["simulated"])
        self.assertNotIn("ais", [b["type"] for b in as_json(view(evidence, hidden_transport_fields=frozenset({"vessel"})))])

    def test_eta_history_marks_latest_unavailable_after_failed_fetch(self):
        row = {"query_number": _A, "queried_at": _FETCH, "data_updated_at": "2026-11-30T00:00:00Z",
               "data_status": "ok", "eta": {"time": "2026-12-03T01:00:00+01:00", "source": "carrier_event"}}
        obs = GroundedObservation("check_schedule_changes", {"container_number": _A}, {
            "data_status": "current_fetch_failed", "simulated": True, "sandbox_query_number": _A,
            "latest": row, "history": [row], "observation_count": 1,
            "comparison": {"status": "earlier", "delta_seconds": -3600},
        }, {})
        block = as_json(view(obs))[1]
        self.assertEqual(block["type"], "eta_history")
        self.assertIsNone(block["latest"])
        self.assertIsNone(block["comparison"])
        self.assertEqual(block["history"][0]["queried_at"], _FETCH)
        self.assertEqual(block["history"][0]["eta"]["time"], "2026-12-03T01:00:00+01:00")

    def test_summary_can_show_only_requested_metrics(self):
        obs = GroundedObservation("get_ledger_summary", {}, {
            "source": "Feishu Sheets", "data_status": "ok", "stores": ["甲店", "乙店"],
            "store_count": 2, "unique_sku_count": 84,
        }, {"ledger_fetched_at": _FETCH})
        block = as_json(view(obs, summary_fields=frozenset({"stores"})))[1]
        self.assertEqual(block["store_count"], 2)
        self.assertIsNone(block["unique_sku_count"])
        self.assertEqual(block["provenance"]["source"], "Feishu Sheets")

    def test_large_geometry_caps_and_zero_coords_survive(self):
        point = {"latitude": 0, "longitude": 0, "source": "safecube_shipment_route"}
        evidence = GroundedObservation("track_associated_vessel", {"container_number": _A}, {
            "data_status": "ok", "simulated": True, "sandbox_query_number": _A,
        }, {"shipments": {_A: {"route_segments": [{"route_type": "SEA", "path": [point] * 1100}]}}})
        block = next(b for b in as_json(view(evidence)) if b["type"] == "ais")
        self.assertTrue(block["route_truncated"])
        self.assertEqual(len(block["route_segments"][0]["path"]), 1024)
        self.assertEqual(block["route_segments"][0]["path"][0]["latitude"], 0)


class SharedRuntimeProjectionTests(unittest.TestCase):
    def setUp(self):
        self.model = ModelProfile("fixture", "fixture", "fixture", "https://example.invalid", "test-secret-key-123")
        self.registry = ModelRegistry([self.model], "fixture")
        self.registry.mark_verified("fixture")
        raw = _FIXTURE.read_text()
        self.external = Mock(get_shipment=Mock(return_value=ShipmentResponse(_A, json.loads(raw), raw, 200, _FETCH)))
        self.assistant_frames = []

    def agent(self, capture):
        seen = self.assistant_frames

        class Client:
            def complete(self, messages, tools, *, timeout):
                seen.append([m.copy() for m in messages])
                if len(seen) == 1:
                    args = json.dumps({"container_number": _A})
                    return ModelReply(calls=(ToolCall("track", "track_container", args),
                                             ToolCall("vessel", "track_associated_vessel", args)))
                return ModelReply(text="模型草稿含不可信坐标 (89, 179)")

            def close(self):
                pass

        agent = LogisticsAgent(self.registry, client_factory=lambda _: Client(), capture_evidence=capture,
                               intent_resolver=preclassified_business,
                               tool_factory=lambda: LogisticsToolSession(safecube=self.external))
        self.addCleanup(agent.close)
        return agent

    def test_uses_native_result_geometry_without_second_request_or_prompt_bloat(self):
        agent = self.agent(True)
        turn = agent.ask(f"请查 {_A} 的船位 AIS 和运输时间线。")
        self.assertEqual(turn.status, "ok")
        self.assertEqual(len(turn.observations), 2)
        self.external.get_shipment.assert_called_once_with(_A)
        sent_tools = [m for m in self.assistant_frames[1] if m["role"] == "tool"]
        self.assertEqual(len(sent_tools), 2)
        self.assertTrue(all("route_segments" not in json.loads(m["content"]) for m in sent_tools))
        data = as_json(turn)
        ais = next(b for b in data if b["type"] == "ais")
        timeline = next(b for b in data if b["type"] == "timeline")
        self.assertEqual(ais["vessel"]["mmsi"], "636023397")
        self.assertNotEqual(ais["container_position"]["longitude"], ais["ais_position"]["longitude"])
        self.assertGreater(sum(len(seg["path"]) for seg in ais["route_segments"]), 50)
        self.assertEqual(timeline["event_count"], 14)
        self.assertSetEqual(set(e["time_kind"] for e in timeline["events"]), {"actual", "estimated"})
        self.assertNotIn("(89, 179)", turn.text)
        self.assertNotIn("raw", json.dumps(data, ensure_ascii=False))

    def test_default_cli_no_capture_and_context_checkpoint_restores_previous_state(self):
        agent = self.agent(False)
        before = agent.checkpoint_context()
        turn = agent.ask(f"请查 {_A} 的船位 AIS 和运输时间线。")
        self.assertEqual(turn.observations, ())
        self.assertTrue(agent.checkpoint_context())
        agent.restore_context(before)
        self.assertEqual(agent.checkpoint_context(), before)


if __name__ == "__main__":
    unittest.main()
