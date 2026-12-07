"""The native Agent uses semantic tools, not a prompt-specific regular expression path."""

from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from agent_loop import LogisticsAgent
from backend_payloads import project_blocks
from llm_client import LLMError, ModelReply, ToolCall
from llm_config import ModelProfile, ModelRegistry
from query_protocol import QueryProtocolError, parse_query_args
from source_catalog import SourceCatalog
from source_workspace import DynamicWorkspace


TRACKER = b"Container No.,Store ID,Store Name,Vessel\nABCU1234567,Y1,Alpha Port,Vessel One\nDEMU1234567,Y2,Beta Port,Vessel Two\n"
LEDGER = b"Container No.,SKU,Product Name,Quantity,Unit\nABCU1234567,0001,Test thing,4,PCS\n"


def completion(name, args):
    return ModelReply(calls=(ToolCall("synthetic-native", name, args),), finish_reason="tool_calls")


class ScriptedProvider:
    def __init__(self, replies):
        self.replies = iter(replies)
        self.schemas = []
        self.requests = []

    def complete(self, messages, tools, *, timeout):
        self.requests.append(deepcopy(messages))
        self.schemas.append({t["function"]["name"] for t in tools})
        result = next(self.replies)
        if isinstance(result, Exception):
            raise result
        return result

    def close(self):
        pass


class CoreProtocolTests(unittest.TestCase):
    def setUp(self):
        tmp = Path(self.enterContext(TemporaryDirectory()))
        self.catalog = SourceCatalog(tmp, feishu_enabled=False)
        self.profile = self.catalog.get(None)[1]
        self.registry = ModelRegistry([ModelProfile("local-fake", "provider", "fake-model",
                                      "https://example.invalid", "fixture-not-a-key")], "local-fake")
        self.registry.mark_verified("local-fake")

    def upload(self, purpose):
        payload = TRACKER if purpose == "tracker" else LEDGER
        draft = self.profile.upload("localfixture.csv", payload)
        self.profile.connect(draft["draft_id"], draft["sheets"][0]["id"], purpose, None)

    def create(self, *replies):
        model = ScriptedProvider(replies)
        workspace = DynamicWorkspace(self.profile, self.profile.generation)
        self.addCleanup(workspace.close)
        outbound = Mock(get_shipment=Mock(side_effect=AssertionError("local tests must not call outside")))
        def tools():
            session = workspace.tool_session()
            session._external._upstream = outbound
            return session
        agent = LogisticsAgent(self.registry, client_factory=lambda _:model, tool_factory=tools,
                               dynamic_queries=True, workspace_aware=True, capture_evidence=True)
        self.addCleanup(agent.close)
        return agent, model, outbound

    def test_paraphrases_do_not_disable_aggregate_schema_or_trust_model_numbers(self):
        self.upload("tracker")
        for prompt in ("看看现在表格涉及到几个门店呢", "这批记录覆盖多少家店？", "How many destination stores?"):
            with self.subTest(prompt=prompt):
                agent, model, outbound = self.create(
                    ModelReply('{"mode":"business","general":"","followup":false,"external":false}'),
                    completion("aggregate_records", '{"field":"store","metric":"distinct_count"}'),
                    ModelReply("There are 9999 stores."))
                turn = agent.ask(prompt)
                self.assertEqual(set(model.schemas[1]), {"inspect_data_sources", "aggregate_records", "query_records", "reconcile_records", "lookup_shipment_scope"})
                self.assertEqual(turn.observations[0].result["value"], 2)
                self.assertIn("**2**", turn.text)
                self.assertNotIn("9999", turn.text)
                outbound.get_shipment.assert_not_called()

    def test_retry_protocol_recovery_keeps_one_grounded_operation(self):
        self.upload("tracker")
        agent, model, _ = self.create(
            ModelReply("business"),
            ModelReply('{"mode":"business","general":"","followup":false,"external":false}'),
            completion("aggregate_records", '{"field":"container_number","metric":"distinct_count"}'),
            ModelReply("value 888"))
        turn = agent.ask("集装箱有几只？")
        self.assertEqual(turn.status, "ok")
        self.assertEqual(turn.llm_requests, 4)
        self.assertEqual([t.name for t in turn.calls], ["aggregate_records"])

    def test_canonical_query_uses_existing_product_block(self):
        self.upload("ledger")
        agent, _, _ = self.create(
            ModelReply('{"mode":"business","general":"","followup":false,"external":false}'),
            completion("query_records",
                       '{"scope":"products","fields":["sku","quantity","unit","container_number"],'
                       '"filters":[{"field":"sku","op":"eq","value":"0001"}]}'), ModelReply(""))
        turn = agent.ask("查 SKU 0001 的数量和柜号")
        table = next(block for block in project_blocks(turn) if block.type == "products")
        self.assertEqual(table.rows[0].sku, "0001")
        self.assertEqual(table.rows[0].quantity, 4)

    def test_nonexistent_box_does_not_become_a_lookup_from_llm_prose(self):
        self.upload("tracker")
        agent, _, outbound = self.create(
            ModelReply('{"mode":"business","general":"","followup":false,"external":true}'),
            completion("track_container", '{"container_number":"ZZZZ0000000"}'),
            ModelReply("Arrived 2027-09-01."), ModelReply("Arrived"))
        turn = agent.ask("这艘船现在在哪里？")
        self.assertEqual(turn.calls[0].status, "unverified_container")
        self.assertNotIn("2027", turn.text)
        outbound.get_shipment.assert_not_called()

    def test_query_parameter_boundary_rejects_unknowns_and_sql_or_python_operations(self):
        for raw in ('{"fields":["sku"],"script":"import os"}',
                    '{"fields":["sku"],"scope":"/tmp/passwords"}',
                    '{"fields":["sku"],"filters":[{"field":"sku","op":"sql","value":"SELECT *"}]}',
                    '{"fields":["sku"],"fields":["sku"]}'):
            with self.subTest(raw=raw), self.assertRaises(QueryProtocolError):
                parse_query_args("query_records", raw)
        self.assertEqual(parse_query_args("reconcile_records", '{"field":"eta","value":null}'), {"field": "eta"})

    def test_verified_missing_field_finishes_without_substituting_unrelated_rows(self):
        self.upload("tracker")
        agent, model, _ = self.create(
            ModelReply('{"mode":"business","general":"","followup":false,"external":false}'),
            completion("aggregate_records", '{"field":"invoice_number","metric":"list_distinct"}'))
        turn = agent.ask("有哪些发票号？")
        self.assertIn("字段未映射", turn.text)
        self.assertEqual(turn.calls[0].status, "field_missing")
        self.assertEqual(len(model.requests), 2)

    def test_authorization_failure_is_never_retried(self):
        agent, _, _ = self.create(LLMError("auth", "fixture", status=403, code="DENIED"))
        turn = agent.ask("共有多少箱？")
        self.assertEqual((turn.status, turn.llm_requests), ("llm_error", 1))


if __name__ == "__main__":
    unittest.main()
