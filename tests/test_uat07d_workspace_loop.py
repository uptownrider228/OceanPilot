"""End-to-end Agent loop with real local catalog and scripted native model replies."""

from copy import deepcopy
import json
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from agent_loop import LogisticsAgent
from agent_tools import INVENTORY_ITEMS_TOOL, INVENTORY_TOOL, SOURCE_STATUS_TOOL
from backend_payloads import project_blocks
from llm_client import ModelReply, ToolCall
from llm_config import ModelProfile, ModelRegistry
from source_catalog import SourceCatalog
from source_workspace import DynamicWorkspace


TRACKER = b"Container No.,Vessel Name,Voyage,ETA,Transport Status\nABCU1234567,Fixture Sea,X-1,2027-01-09,Booked\n"
LEDGER = b"Container No.,SKU,Product Name,Quantity,Unit\nABCU1234567,0001,Sample,4,PCS\n"
EDUCATIONAL = "Here is a general explanation."


class Script:
    def __init__(self, *steps):
        self.steps = list(steps)
        self.cases = []

    def complete(self, messages, tools, *, timeout):
        self.cases.append((deepcopy(messages), [t["function"]["name"] for t in tools]))
        return self.steps.pop(0)

    def close(self):
        pass


def intent(mode, *, followup=False):
    return ModelReply(json.dumps({"mode": mode, "general": "", "followup": followup}))


def native(name):
    return ModelReply("", calls=(ToolCall("call_test", name, "{}"),), finish_reason="tool_calls")


class AdaptiveNativeToolLoop(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(TemporaryDirectory())
        self.profile = SourceCatalog(tmp, feishu_enabled=False).get(None)[1]
        self.registry = ModelRegistry([ModelProfile("qa", "fixture", "fixture-flash",
                                                     "https://example.invalid", "fixture-secret-value")], "qa")
        self.registry.mark_verified("qa")
        self.external = self.enterContext(patch("safecube_client.SafecubeClient.from_env",
                                               side_effect=AssertionError("Unexpected external request.")))

    def load(self, purpose):
        content = TRACKER if purpose == "tracker" else LEDGER
        draft = self.profile.upload(purpose + "-private-file-name.csv", content)
        self.profile.connect(draft["draft_id"], draft["sheets"][0]["id"], purpose, None)

    def agent(self, *steps):
        script = Script(*steps)
        workspace = DynamicWorkspace(self.profile, self.profile.generation)
        self.addCleanup(workspace.close)
        agent = LogisticsAgent(self.registry, client_factory=lambda _: script,
                               tool_factory=workspace.tool_session, workspace_aware=True, capture_evidence=True)
        self.addCleanup(agent.close)
        return agent, script

    def test_scope_guard_overrides_misclassified_concrete_counts_and_does_not_send_raw_metadata(self):
        self.load("tracker")
        agent, script = self.agent(intent("personal"), native(INVENTORY_TOOL), ModelReply("Invent 5 containers."))
        turn = agent.ask("当前登记的集装箱有多少个？")
        self.assertEqual([call.name for call in turn.calls], [INVENTORY_TOOL])
        self.assertIn("1 个集装箱", turn.text)
        self.assertNotIn("5", turn.text)
        self.assertNotIn("ABCU1234567", turn.text)  # count-only
        messages, schemas = script.cases[1]
        self.assertEqual(schemas, [INVENTORY_TOOL])
        meta = next(json.loads(m["content"]) for m in messages if "runtime_workspace_capabilities" in m["content"])
        capability = meta["metadata_for_tool_selection_only"]
        self.assertEqual(capability["sources"][0]["purpose"], "tracker")
        self.assertTrue(capability["capabilities"]["containers"])
        self.assertFalse(capability["capabilities"]["items"])
        self.assertNotIn("private-file-name", str(messages))
        self.assertNotIn("ABCU1234567", str(messages))
        self.external.assert_not_called()

    def test_actual_status_overrides_user_claim_and_preserves_prior_inventory(self):
        self.load("tracker")
        agent, _ = self.agent(intent("business"), native(INVENTORY_TOOL), ModelReply(""),
                              intent("direct"), native(SOURCE_STATUS_TOOL), ModelReply("By SKU also active."),
                              intent("business", followup=True), native(INVENTORY_ITEMS_TOOL), ModelReply("Invent some goods"))
        start = agent.ask("列出我在台账里的所有柜号。")
        self.assertIn("ABCU1234567", start.text)
        sources = agent.ask("我已上传商品台账，你确认当前数据源都连接了吗？")
        self.assertEqual(sources.calls[0].name, SOURCE_STATUS_TOOL)
        self.assertIn("By Container", sources.text)
        self.assertNotIn("By SKU", sources.text)
        products = agent.ask("这些柜子内有什么商品？")
        self.assertEqual(products.calls[0].name, INVENTORY_ITEMS_TOOL)
        self.assertEqual(products.calls[0].status, "items_source_unavailable")
        self.assertIn("没有可用的商品明细", products.text)
        self.assertEqual([b.type for b in project_blocks(products)], ["text"])
        self.external.assert_not_called()

    def test_saved_eta_stays_local_and_has_non_live_label(self):
        self.load("tracker")
        agent, script = self.agent(intent("business"), native(INVENTORY_TOOL), ModelReply(""))
        turn = agent.ask("只看台账里记录的所有集装箱 ETA 和运输状态，不要查实时。")
        self.assertIn("2027-01-09", turn.text)
        self.assertIn("Booked", turn.text)
        self.assertIn("非实时", turn.text)
        self.assertEqual(script.cases[1][1], [INVENTORY_TOOL])
        self.assertEqual(turn.tool_io.safecube_requests, 0)

    def test_both_sources_deduplicate_and_items_project_to_existing_table(self):
        self.load("ledger")
        self.load("tracker")
        agent, _ = self.agent(intent("business"), native(INVENTORY_TOOL), ModelReply(""),
                              intent("business", followup=True), native(INVENTORY_ITEMS_TOOL), ModelReply(""))
        first = agent.ask("我现在总共有几个集装箱？")
        self.assertIn("1 个集装箱", first.text)
        second = agent.ask("这些柜子内有哪些商品？")
        product = next(b for b in project_blocks(second) if b.type == "products")
        self.assertEqual(product.matched_rows, 1)
        self.assertEqual(product.rows[0].sku, "0001")
        self.assertEqual(second.tool_io.safecube_requests, 0)

    def test_source_change_old_scope_does_not_assert_stale_records(self):
        self.load("tracker")
        agent, _ = self.agent(intent("business"), native(INVENTORY_TOOL), ModelReply(""))
        self.profile.disconnect(next(iter(self.profile.describe()["sources"]))["id"])
        turn = agent.ask("现有库存中有哪些柜号？")
        self.assertEqual(turn.calls[0].status, "source_changed")
        self.assertNotIn("ABCU1234567", turn.text)
        self.assertIn("更换", turn.text)


if __name__ == "__main__":
    unittest.main()
