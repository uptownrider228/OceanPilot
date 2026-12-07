"""Phase 04 离线测试：模拟 Chat Completions，复用已捕获的沙盒 fixture。"""

from copy import deepcopy
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import logistics_tools
import chat_agent
from agent_fixtures import preclassified_business
from agent_loop import Limits, LogisticsAgent
from agent_intent import query_scope
from agent_tools import LogisticsToolSession, ToolIO, tool_schemas, validate_tool_call
from feishu_client import FeishuError
import openai
from llm_client import LLMError, ModelReply, OpenAICompatibleClient, ToolCall, Usage, verify_model
from llm_config import ModelConfigError, ModelProfile, ModelRegistry, load_model_registry
from safecube_client import SafecubeError, ShipmentResponse


C1, C2 = "ZZZZ0000000", "ZZZZ100000"
S1, S2 = "波士顿门店", "盐湖城门店"
SKU = "000900017"
ROOT = Path(logistics_tools.__file__).resolve().parent / "tests" / "fixtures"
ROWS = [
    {"contract_number": c, "sku": SKU, "product_name": label, "quantity": n,
     "quantity_unit": "CTN", "store": s, "ledger_container_number": b}
    for c, s, b, label, n in (("DEMO-A-001", S1, C1, "测试样品 A", 70),
                              ("DEMO-B-002", S2, C2, "测试样品 B", 18))
]


def fixture_client():
    def fetch(n):
        raw = (ROOT / f"{n}.json").read_text()
        return ShipmentResponse(n, json.loads(raw), raw, 200, "2026-11-29T16:58:02+00:00")
    return Mock(get_shipment=Mock(side_effect=fetch))


def tool(name, args, id="call-1"):
    return ModelReply(calls=(ToolCall(id, name, args if isinstance(args, str) else json.dumps(args)),),
                      usage=Usage(10, 5, 15))


class ScriptedClient:
    def __init__(self, replies):
        self.replies, self.sent = iter(replies), []

    def complete(self, messages, schemas, *, timeout):
        self.sent.append((deepcopy(messages), deepcopy(schemas), timeout))
        reply = next(self.replies)
        if isinstance(reply, Exception):
            raise reply
        return reply

    def close(self):
        pass


def register():
    profiles = [ModelProfile("one", "fixture-a", "model-a", "https://a.example/v1", "test-secret-one"),
                ModelProfile("two", "fixture-b", "model-b", "https://b.example/v1", "test-secret-two")]
    r = ModelRegistry(profiles, "one")
    r.mark_verified("one")
    return r


class ConfigTests(unittest.TestCase):
    def test_config_allowlist_and_tool_probe_gate(self):
        with TemporaryDirectory() as temp, patch.dict(os.environ, {}, clear=True):
            p = Path(temp)
            (p / ".env").write_text("LLM_PROVIDER=fixture-a\nLLM_MODEL=model-a\n"
                                    "LLM_BASE_URL=https://a.example/v1\nLLM_API_KEY=synthetic-secret\n"
                                    "LLM_OTHER_KEY=secondary-secret\n")
            (p / "llm_models.local.json").write_text(json.dumps({"models": [{
                "id": "secondary", "provider": "fixture-b", "model": "model-b",
                "base_url": "https://b.example/v1", "api_key_env": "LLM_OTHER_KEY",
            }]}))
            r = load_model_registry(p / ".env")
        self.assertFalse(any(item["verified"] for item in r.models()))
        self.assertNotIn("synthetic-secret", repr(r.candidate()))
        self.assertNotIn("api_key", r.models()[0])
        with self.assertRaises(ModelConfigError):
            r.select("secondary")
        with self.assertRaises(ModelConfigError):
            r.candidate("https://evil.example/v1")
        wire = ScriptedClient([tool("probe_echo", {"text": "ping"}),
                               ModelReply("LOGISTICS_PROBE_OK", usage=Usage(2, 3, 5))])
        usage = verify_model(r, "secondary", client_factory=lambda _: wire)
        self.assertEqual(usage.total_tokens, 20)
        self.assertEqual(wire.sent[1][0][-1]["tool_call_id"], "call-1")
        self.assertEqual(r.select("secondary").model, "model-b")
        with self.assertRaises(ModelConfigError):
            r.select()

    def test_failed_probe_never_marks_model_usable(self):
        r = register()
        with self.assertRaises(LLMError):
            verify_model(r, "one", client_factory=lambda _: ScriptedClient([ModelReply("not a tool call")]))
        with self.assertRaises(ModelConfigError):
            r.select("one")

    def test_bad_config_fails_without_echoing_secret(self):
        for add in ("", "LLM_EXTRA_BODY='{\"messages\":[]}'\n"):
            with self.subTest(add=bool(add)), TemporaryDirectory() as temp, patch.dict(os.environ, {}, clear=True):
                p = Path(temp) / ".env"
                url = "https://a.example/v1" if add else "http://untrusted.example"
                p.write_text(f"LLM_PROVIDER=test\nLLM_MODEL=test\nLLM_BASE_URL={url}\n"
                             f"LLM_API_KEY=synthetic-secret\n{add}")
                with self.assertRaises(ModelConfigError) as raised:
                    load_model_registry(p)
                self.assertNotIn("synthetic-secret", str(raised.exception))


class WireAdapterTests(unittest.TestCase):
    def test_adapter_builds_native_schema_and_drops_reasoning_extension(self):
        profile = ModelProfile("one", "fixture-a", "model-a", "https://a.example/v1", "test-secret-one",
                               {"a_vendor_flag": False})
        with patch("llm_client.openai.OpenAI") as sdk, patch("llm_client.openai.DefaultHttpxClient") as transport:
            create = sdk.return_value.chat.completions.create
            create.return_value = SimpleNamespace(
                choices=[SimpleNamespace(finish_reason="tool_calls", message=SimpleNamespace(
                    content=None, reasoning_content="private-vendor-extension", tool_calls=[
                        SimpleNamespace(id="native-id", function=SimpleNamespace(name="query_by_sku", arguments='{"sku":"001"}'))
                    ],
                ))],
                usage=SimpleNamespace(prompt_tokens=2, completion_tokens=3, total_tokens=5),
            )
            client = OpenAICompatibleClient(profile)
            reply = client.complete([{"role": "user", "content": "find SKU"}], tool_schemas(), timeout=2)
            client.close()
        self.assertNotIn("private-vendor-extension", repr(reply))
        self.assertEqual(reply.calls[0].id, "native-id")
        self.assertEqual(reply.usage.total_tokens, 5)
        self.assertEqual(sdk.call_args.kwargs["max_retries"], 0)
        transport.assert_called_once_with(follow_redirects=False)
        self.assertEqual(create.call_args.kwargs["extra_body"], {"a_vendor_flag": False})
        self.assertEqual(create.call_args.kwargs["tool_choice"], "auto")

    def test_generic_sdk_exception_does_not_leak_details(self):
        profile = register().candidate()
        with patch("llm_client.openai.OpenAI") as sdk, patch("llm_client.openai.DefaultHttpxClient"):
            sdk.return_value.chat.completions.create.side_effect = openai.OpenAIError(profile.api_key)
            client = OpenAICompatibleClient(profile)
            with self.assertRaises(LLMError) as error:
                client.complete([], [], timeout=2)
        self.assertNotIn(profile.api_key, str(error.exception))


class ToolTests(unittest.TestCase):
    def setup_tools(self):
        reader, external = Mock(return_value=ROWS), fixture_client()
        return LogisticsToolSession(reader=reader, mapping_loader=lambda: {C1.lower(): C1, C2.lower(): C2},
                                    safecube=external), reader, external

    def test_schema_and_validation(self):
        schemas = {s["function"]["name"]: s["function"]["parameters"] for s in tool_schemas()}
        self.assertEqual(len(schemas), 12)
        self.assertEqual(schemas.pop("get_ledger_summary")["required"], [])
        self.assertTrue(all(s["additionalProperties"] is False and len(s["required"]) == 1 for s in schemas.values()))
        for args in ('{"sku":900017}', '{"sku":"000900017","base_url":"x"}', '{"sku":"a","sku":"b"}',
                     '[]', '{}', 'malformed', '{"sku":"   "}', '{"sku":"a\u0001b"}'):
            self.assertEqual(validate_tool_call("query_by_sku", args)[1], "invalid_arguments")
        self.assertEqual(validate_tool_call("query_by_sku", '{"sku":"000900017"}'), (SKU, None))
        self.assertEqual(validate_tool_call("write_sheet", "{}")[1], "unknown_tool")

    def test_store_contract_sku_tools_reuse_one_ledger(self):
        session, reader, external = self.setup_tools()
        self.assertEqual(session.execute("query_by_store", S1)["containers"], [C1])
        self.assertEqual(session.execute("query_by_contract", "DEMO-B-002")["items"][0]["store"], S2)
        self.assertEqual(session.execute("query_by_sku", SKU)["matched_item_rows"], 2)
        reader.assert_called_once_with()
        external.get_shipment.assert_not_called()

    def test_store_ambiguity_and_unknown_never_track(self):
        session, _, external = self.setup_tools()
        issue = session.execute("track_store_shipments", "门店")
        self.assertEqual(issue["data_status"], "ambiguous_store")
        self.assertEqual(issue["candidate_stores"], [S1, S2])
        self.assertEqual(session.execute("query_by_store", "无此门店")["data_status"], "not_found")
        external.get_shipment.assert_not_called()

    def test_contract_eta_and_timeline_share_one_fetch(self):
        session, _, external = self.setup_tools()
        response = session.execute("track_contract_shipments", "DEMO-A-001")
        self.assertEqual(response["shipments"][0]["tracking"]["transport_status"], "IN_TRANSIT")
        events = session.execute("track_container", C1)
        self.assertEqual(events["event_count"], 14)
        self.assertNotIn("raw", events["events"][0])
        self.assertEqual(session.execute("get_eta", C1)["eta"], events["eta"])
        external.get_shipment.assert_called_once_with(C1)

    def test_safecube_and_feishu_errors_do_not_expose_raw_exception(self):
        external = Mock(get_shipment=Mock(side_effect=SafecubeError("provider", "secret-text", http_status=503)))
        reader = Mock(side_effect=FeishuError("secret-text"))
        session = LogisticsToolSession(safecube=external, reader=reader)
        self.assertEqual(session.execute("get_eta", C1)["error"], "safecube_failed")
        self.assertEqual(session.execute("query_by_store", S1)["error"], "feishu_read_failed")
        self.assertEqual(session.execute("query_by_contract", "DEMO-B-002")["error"], "feishu_read_failed")
        session.execute("track_container", C1)
        external.get_shipment.assert_called_once_with(C1)
        reader.assert_called_once_with()
        self.assertEqual(session.stats(), ToolIO(feishu_reads=1, safecube_requests=1))


class LoopTests(unittest.TestCase):
    def setup_agent(self, replies, *, limits=Limits(), factory=None):
        registry = register()
        wire = ScriptedClient(replies)
        external = fixture_client()
        session_factory = factory or (lambda: LogisticsToolSession(
            reader=lambda: ROWS, mapping_loader=lambda: {C1.lower(): C1, C2.lower(): C2}, safecube=external))
        agent = LogisticsAgent(registry, client_factory=lambda _: wire, tool_factory=session_factory, limits=limits,
                               intent_resolver=preclassified_business)
        self.addCleanup(agent.close)
        return agent, registry, wire, external

    def test_multistep_protocol_and_token_sum(self):
        a, _, wire, external = self.setup_agent([
            tool("query_by_store", {"store": S1}, "store"),
            tool("get_eta", {"container_number": C1}, "eta"),
            ModelReply("波士顿一柜，预计当地时间 12 月 6 日到港。", usage=Usage(4, 2, 6)),
        ])
        turn = a.ask("波士顿门店的柜子什么时候到港？")
        self.assertEqual([t.name for t in turn.calls], ["query_by_store", "get_eta"])
        self.assertEqual(turn.llm_requests, 3)
        self.assertEqual(turn.tool_io, ToolIO(1, 1))
        self.assertEqual(turn.calls[0].arguments, {"store": S1})
        self.assertEqual(turn.calls[1].result["eta"]["source"], "carrier_event")
        self.assertEqual(turn.usage.total_tokens, 36)
        self.assertIn("沙盒", turn.text)
        roles = [message["role"] for message in wire.sent[2][0]]
        self.assertEqual(roles, ["system", "user", "assistant", "tool", "assistant", "tool"])
        self.assertEqual(wire.sent[2][0][-1]["tool_call_id"], "eta")
        external.get_shipment.assert_called_once_with(C1)

    def test_parallel_returned_calls_have_one_tool_response_each(self):
        a, _, wire, external = self.setup_agent([
            ModelReply(calls=(ToolCall("x", "query_by_sku", '{"sku":"000900017"}'),
                              ToolCall("y", "track_container", '{"container_number":"ZZZZ0000000"}'))),
            ModelReply("找到两票，同时查到一个在途沙盒柜。"),
        ])
        turn = a.ask("查 SKU 和第一柜的运输时间线")
        self.assertEqual(turn.status, "ok")
        self.assertEqual([m["tool_call_id"] for m in wire.sent[1][0] if m["role"] == "tool"], ["x", "y"])
        external.get_shipment.assert_called_once_with(C1)

    def test_wrong_tool_parameters_and_unknown_name_never_execute(self):
        stub = Mock(stats=Mock(return_value=ToolIO()))
        a, _, _, _ = self.setup_agent([
            tool("query_by_sku", '{"sku":900017}', "a"),
            tool("shell", '{"command":"x"}', "b"),
            ModelReply("编造结果"),
        ], factory=lambda: stub)
        result = a.ask("查 SKU")
        self.assertEqual([c.status for c in result.calls], ["invalid_arguments", "unknown_tool"])
        self.assertEqual(result.status, "tool_error")
        self.assertNotIn("编造结果", result.text)
        stub.execute.assert_not_called()

    def test_multi_turn_and_switch_use_only_neutral_history(self):
        a, registry, wire, _ = self.setup_agent([
            tool("query_by_store", {"store": S1}), ModelReply("波士顿门店一柜。"),
            tool("query_by_store", {"store": S1}), ModelReply("这批有示例商品。"),
            tool("get_eta", {"container_number": C1}), ModelReply("预计 12 月到港。"),
        ])
        a.ask("给我查波士顿的柜")
        with self.assertRaises(ModelConfigError):
            a.switch_model("two")
        registry.mark_verified("two")
        a.switch_model("two")
        a.ask("这些柜子里有哪些商品？")
        second_messages = wire.sent[2][0]
        self.assertIn("波士顿", json.dumps(second_messages, ensure_ascii=False))
        self.assertIn("previous_lookup_references_only", json.dumps(second_messages, ensure_ascii=False))
        self.assertNotIn("测试样品 A", json.dumps(second_messages, ensure_ascii=False))
        self.assertTrue(all(m["role"] in ("system", "user", "assistant") and "tool_calls" not in m for m in second_messages))
        result = a.ask("那预计什么时候到港？", model_id="one")
        self.assertEqual(result.model_id, "one")
        self.assertIn("沙盒", result.text)

    def test_reset_removes_history(self):
        a, _, wire, _ = self.setup_agent([tool("query_by_store", {"store": S1}), ModelReply("一柜。"), ModelReply("没有依据")])
        a.ask("查询波士顿")
        a.reset()
        self.assertEqual(a.ask("And now?").status, "no_evidence")
        self.assertEqual(len(wire.sent[2][0]), 2)

    def test_round_call_limit_and_short_safe_summary(self):
        a, _, wire, _ = self.setup_agent([
            tool("query_by_store", {"store": S1}, "a"),
            tool("query_by_store", {"store": S1}, "b"),
        ], limits=Limits(tool_rounds=1, tool_calls=1))
        r = a.ask("查询")
        self.assertEqual(r.status, "budget")
        self.assertEqual(len(r.calls), 1)
        self.assertEqual(wire.sent[1][1], [])

    def test_model_and_tool_timeouts_do_not_expose_exceptions(self):
        a, _, _, _ = self.setup_agent([LLMError("timeout", "secret")])
        self.assertEqual(a.ask("查询").status, "timeout")
        def slow(*_):
            time.sleep(0.06)
            return {"data_status": "ok"}
        session = Mock(execute=Mock(side_effect=slow), stats=Mock(return_value=ToolIO()))
        b, _, _, _ = self.setup_agent([tool("query_by_store", {"store": S1})],
                                     limits=Limits(tool_seconds=.005), factory=lambda: session)
        result = b.ask("查询")
        self.assertEqual(result.calls[0].status, "tool_timeout")
        self.assertNotIn("secret", result.text)
        self.assertTrue(session.cancel.called)

    def test_unknown_store_follows_actual_tool_result(self):
        a, _, wire, _ = self.setup_agent([tool("query_by_store", {"store": "无此门店"}), ModelReply("没有查到这个门店。")])
        result = a.ask("无此门店有哪些货？")
        self.assertIn("没有", result.text)
        self.assertIn('"data_status":"not_found"', wire.sent[1][0][-1]["content"])

    def test_trace_logs_validated_args_summary_and_actual_dedup(self):
        calls = (ToolCall("box", "track_container", json.dumps({"container_number": C1})),
                 ToolCall("eta", "get_eta", json.dumps({"container_number": C1})))
        a, _, _, external = self.setup_agent([ModelReply(calls=calls), ModelReply("沙盒 ETA 已查。")])
        result = a.ask("查柜和 ETA")
        self.assertEqual(result.tool_io, ToolIO(0, 1))
        self.assertEqual(result.llm_requests, 2)
        self.assertEqual(result.calls[0].result["event_count"], 14)
        self.assertNotIn("events", result.calls[0].result)
        self.assertEqual(result.calls[1].arguments, {"container_number": C1})
        external.get_shipment.assert_called_once_with(C1)

    def test_invalid_secret_parameter_never_reaches_tool_or_trace(self):
        stub = Mock(stats=Mock(return_value=ToolIO()))
        secret = "sk-synthetic.NotARealKey"
        a, _, wire, _ = self.setup_agent([
            tool("query_by_sku", {"sku": secret}), ModelReply("没有结果"),
        ], factory=lambda: stub)
        result = a.ask(f"查 {secret}")
        self.assertEqual(result.calls[0].arguments, {})
        self.assertEqual(result.calls[0].status, "invalid_arguments")
        self.assertNotIn(secret, json.dumps(wire.sent))
        stub.execute.assert_not_called()

    def test_tool_failure_does_not_create_success_from_previous_evidence(self):
        a, _, _, _ = self.setup_agent([
            tool("query_by_store", {"store": S1}), ModelReply("第一轮已查。"),
            tool("query_by_sku", {"sku": 10}), ModelReply("伪造答案"),
        ])
        a.ask("查门店")
        result = a.ask("再查 SKU")
        self.assertEqual(result.status, "tool_error")
        self.assertNotIn("伪造答案", result.text)

    def test_followup_eta_from_ledger_only_requires_fresh_tracking(self):
        a, _, wire, external = self.setup_agent([
            tool("query_by_store", {"store": S1}), ModelReply("第一轮已查。"),
            ModelReply("预计 1999 年到港，船名 FAKE SHIP。"),
            tool("get_eta", {"container_number": C1}), ModelReply("模型仍说 1999 年。"),
        ])
        a.ask("查波士顿门店")
        result = a.ask("那预计什么时候到港？")
        self.assertEqual(result.llm_requests, 3)
        self.assertEqual(result.tool_io.safecube_requests, 1)
        self.assertIn("2026-12-06T15:00:00-06:00", result.text)
        self.assertIn("Sandbox", result.text)
        self.assertNotIn("1999", result.text)
        self.assertNotIn("FAKE SHIP", json.dumps(wire.sent, ensure_ascii=False))
        external.get_shipment.assert_called_once_with(C1)

    def test_fabricated_transport_is_not_shown_if_model_still_skips_tool(self):
        a, _, _, external = self.setup_agent([ModelReply("虚构 ETA 1980"), ModelReply("虚构 ETA 1981")])
        result = a.ask("那预计什么时候到港？")
        self.assertEqual(result.status, "no_evidence")
        self.assertNotIn("198", result.text)
        external.get_shipment.assert_not_called()

    def test_upstream_timeout_is_reported_without_an_extra_correction(self):
        upstream = Mock(get_shipment=Mock(side_effect=SafecubeError("timeout", "raw exception")))
        a, _, _, _ = self.setup_agent(
            [tool("get_eta", {"container_number": C1}), ModelReply("没有结果")],
            factory=lambda: LogisticsToolSession(safecube=upstream),
        )
        result = a.ask("这个柜的 ETA？")
        self.assertEqual(result.status, "timeout")
        self.assertEqual(result.tool_io.safecube_requests, 1)
        self.assertNotIn("raw exception", result.text)

    def test_403_stops_current_turn_with_diagnostics(self):
        error = LLMError("auth", "已过滤", status=403, code="AccessDenied.Unpurchased", request_id="request-test")
        agent, _, wire, _ = self.setup_agent([error])
        result = agent.ask("测试")
        self.assertEqual((result.llm_http_status, result.llm_error_code, result.llm_request_id),
                         (403, "AccessDenied.Unpurchased", "request-test"))
        self.assertEqual(result.llm_requests, 1)
        self.assertEqual(len(wire.sent), 1)

    def test_cli_403_stops_before_entering_dialog(self):
        error = LLMError("auth", "模型服务返回 HTTP 403。", status=403, code="AccessDenied.Unpurchased",
                         request_id="request-test")
        with (patch.object(chat_agent, "load_model_registry", return_value=register()),
              patch.object(chat_agent, "verify_model", side_effect=error) as verify,
              patch.object(chat_agent, "LogisticsAgent") as agent,
              patch.object(chat_agent.sys, "argv", ["chat_agent.py"]),
              redirect_stdout(StringIO()), redirect_stderr(StringIO()) as stderr):
            self.assertEqual(chat_agent.main(), 1)
        verify.assert_called_once()
        agent.assert_not_called()
        self.assertIn("request-test", stderr.getvalue())

    def test_internal_product_query_survives_truncation_and_rejects_model_facts(self):
        store = "任意测试门店"
        ledger = [{**ROWS[0], "store": store, "sku": f"{i:08d}", "product_name": f"测试货品 {i}", "quantity": i}
                  for i in range(1, 85)]
        out = Mock(get_shipment=Mock())
        a, _, wire, _ = self.setup_agent([
            tool("query_by_store", {"store": store}),
            ModelReply("正确商品是测试货品 1，另添加编造的 ETA 2001 年。"),
        ], factory=lambda: LogisticsToolSession(reader=lambda: ledger, safecube=out))
        result = a.ask(f"{store}，只列这些柜子的商品明细。\n不需要查询运输状态。")
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.tool_io, ToolIO(1, 0))
        self.assertNotIn("2001", result.text)
        self.assertIn("84", result.text)
        self.assertIn("00000001 · 测试货品 1 · 1 CTN", result.text)
        self.assertIn("仅展示前三行", result.text)
        self.assertTrue(result.calls[0].result["items_truncated"])
        self.assertEqual(result.calls[0].result["item_preview_count"], 18)
        raw = json.loads(wire.sent[1][0][-1]["content"])
        self.assertEqual((raw["matched_item_rows"], len(raw["items"]), raw["items_truncated"]), (84, 18, True))
        self.assertEqual(raw["items"][0]["sku"], "00000001")
        self.assertEqual(raw["items"][0]["product_name"], "测试货品 1")
        self.assertEqual(raw["items"][0]["quantity"], 1)
        self.assertEqual({item["function"]["name"] for item in wire.sent[0][1]},
                         {"query_by_store", "query_by_contract", "query_by_sku", "query_by_container"})
        out.get_shipment.assert_not_called()

    def test_dispatch_does_not_execute_excluded_transport_even_if_model_requests_it(self):
        a, _, _, upstream = self.setup_agent([
            ModelReply(calls=(
                ToolCall("not-allowed", "get_eta", json.dumps({"container_number": C1})),
                ToolCall("items", "query_by_store", json.dumps({"store": S1})),
            )),
            ModelReply("返回商品。"),
        ])
        result = a.ask(f"请查 {S1} 商品，ETA 和运输状态都不用查。")
        self.assertEqual(result.status, "ok")
        self.assertEqual([call.status for call in result.calls], ["transport_excluded", "ok"])
        self.assertIn("测试样品 A", result.text)
        upstream.get_shipment.assert_not_called()

    def test_mixed_request_keeps_items_when_transport_evidence_is_missing(self):
        a, _, _, external = self.setup_agent([
            tool("query_by_store", {"store": S1}),
            ModelReply("编造的 ETA 1995 年。"), ModelReply("仍编造的 ETA 1995 年。"),
        ])
        result = a.ask(f"查询 {S1} 商品明细，也请查询 ETA。")
        self.assertEqual(result.status, "transport_unverified")
        self.assertIn("测试样品 A", result.text)
        self.assertIn("没有取得可核实的运输结果", result.text)
        self.assertNotIn("1995", result.text)
        external.get_shipment.assert_not_called()

    def test_exclusion_does_not_leak_into_later_affirmative_eta_followup(self):
        a, _, wire, external = self.setup_agent([
            tool("query_by_store", {"store": S1}), ModelReply("商品结果。"),
            tool("get_eta", {"container_number": C1}), ModelReply("沙盒 ETA。"),
        ])
        first = a.ask(f"查 {S1} 商品明细，不用查运输状态。")
        second = a.ask("现在请查这些柜子的 ETA，但不用查运输状态。")
        self.assertEqual(first.tool_io, ToolIO(1, 0))
        self.assertEqual(second.tool_io, ToolIO(0, 1))
        self.assertIn(C1, json.dumps(wire.sent[2][0], ensure_ascii=False))
        self.assertIn("2026-12-06T15:00:00-06:00", second.text)
        self.assertIn("Sandbox", second.text)
        self.assertNotIn("IN_TRANSIT", second.text)
        external.get_shipment.assert_called_once_with(C1)

    def test_standalone_exclusion_does_not_construct_an_eta_request(self):
        a, _, _, external = self.setup_agent([ModelReply("不查状态。")])
        result = a.ask("不需要查询运输状态。")
        self.assertEqual(result.status, "transport_excluded")
        self.assertEqual(result.llm_requests, 1)
        external.get_shipment.assert_not_called()

    def test_ledger_followup_recovers_when_model_repeats_stale_prose(self):
        a, _, wire, external = self.setup_agent([
            tool("query_by_store", {"store": S1}), ModelReply("第一轮商品结果。"),
            ModelReply("直接复述旧商品结果。"),
            tool("query_by_store", {"store": S1}), ModelReply("本轮商品结果。"),
        ])
        a.ask(f"查 {S1} 商品")
        result = a.ask("这些柜子的商品明细呢？不需要查询运输状态。")
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.tool_io, ToolIO(1, 0))
        retry = json.dumps(wire.sent[3][0], ensure_ascii=False)
        self.assertIn("previous_lookup_references_only", retry)
        self.assertIn(S1, retry)
        self.assertNotIn("测试样品 A", retry)
        self.assertNotIn("直接复述旧商品结果", retry)
        external.get_shipment.assert_not_called()

    def test_missing_ledger_result_is_not_reported_as_excluded_transport(self):
        a, _, _, _ = self.setup_agent([ModelReply("只输出旧商品。"), ModelReply("仍未查。")])
        result = a.ask("查商品明细，不需要运输状态。")
        self.assertEqual(result.status, "no_evidence")
        self.assertEqual(result.tool_io.feishu_reads, 0)
        self.assertNotIn("旧商品", result.text)


class IntentAndTerminalTests(unittest.TestCase):
    def test_transport_scope_by_clause(self):
        cases = [
            ("列商品名称、SKU 和数量", set(), set(), False),
            ("只查商品明细不需要查询运输状态和ETA", set(), {"status", "eta"}, False),
            ("列台账里的商品；不用查\n运输状态", set(), {"status"}, False),
            ("列商品清单，“运输状态”不用查", set(), {"status"}, False),
            ("查名称包含“运输状态”的商品", set(), set(), False),
            ("只查商品和 ETA", {"eta"}, set(), True),
            ("只查商品明细也要看ETA", {"eta"}, set(), True),
            ("查ETA不查运输状态", {"eta"}, {"status"}, True),
            ("列商品，不需要查运输状态，但请查 ETA", {"eta"}, {"status"}, True),
            ("别查船名，但预计什么时候到港？", {"eta"}, {"vessel"}, True),
            ("我不知道 ETA，帮我确认一下", {"eta"}, set(), True),
            ("那这批货现在到哪了？", {"status"}, set(), True),
            ("分别查询这些柜子的ETA", {"eta"}, set(), True),
            ("暂时不用查船位。\n请提供 ETA。", {"eta"}, {"vessel"}, True),
            ("List the items; no need to check shipment status or ETA.", set(), {"status", "eta"}, False),
            ("List products without tracking; however, include ETA.", {"eta"}, {"tracking"}, True),
            ("Please list products, not ETA.", set(), {"eta"}, False),
            ("Don't skip ETA.", {"eta"}, set(), True),
        ]
        for phrase, expected, excluded, allows in cases:
            with self.subTest(phrase=phrase):
                scope = query_scope(phrase)
                self.assertEqual(scope.requested, expected)
                self.assertEqual(scope.excluded, excluded)
                self.assertEqual(scope.allows_transport, allows)

    def test_cli_multiline_is_one_turn_but_normal_lines_are_independent(self):
        fake = Mock(ask=Mock(return_value=SimpleNamespace(llm_http_status=None)))
        lines = ["/paste", "请查账册商品", "", "不需要查询运输状态", "/new", "/send",
                 "第一条普通问题", "第二条普通问题", "/quit"]
        with (patch.object(chat_agent, "load_model_registry", return_value=register()),
              patch.object(chat_agent, "_probe", return_value="ok"),
              patch.object(chat_agent, "LogisticsAgent", return_value=fake),
              patch.object(chat_agent, "_print_turn"),
              patch.object(chat_agent.sys, "argv", ["chat_agent.py"]),
              patch("builtins.input", side_effect=lines),
              redirect_stdout(StringIO()), redirect_stderr(StringIO())):
            self.assertEqual(chat_agent.main(), 0)
        self.assertEqual([c.args[0] for c in fake.ask.call_args_list],
                         ["请查账册商品\n\n不需要查询运输状态\n/new", "第一条普通问题", "第二条普通问题"])
        fake.reset.assert_not_called()

    def test_cli_paste_cancel_and_unsubmitted_eof(self):
        with patch("builtins.input", side_effect=["/paste", "未提交", "/cancel"]), redirect_stdout(StringIO()):
            self.assertEqual(chat_agent._read_submission(), ("", False))
        with (patch("builtins.input", side_effect=["/paste", "未提交", EOFError()]), redirect_stdout(StringIO()),
              self.assertRaises(EOFError)):
            chat_agent._read_submission()
