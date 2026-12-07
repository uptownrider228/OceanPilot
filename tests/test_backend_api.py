"""The Phase 06 HTTP contract, exercised without production credentials."""

import json
from threading import Event
import unittest
from unittest.mock import Mock
from uuid import uuid4

from fastapi.testclient import TestClient

from agent_fixtures import preclassified_business
from agent_loop import LogisticsAgent, TurnResult
from agent_tools import LogisticsToolSession, ToolIO
from backend_api import create_app
from llm_client import LLMError, ModelReply, ToolCall, Usage
from llm_config import ModelConfigError, ModelProfile, ModelRegistry


SECRET = uuid4().hex  # Ephemeral dummy value; the fixture provider never goes online.


def whitelist():
    return ModelRegistry([ModelProfile(alias, "fixture", alias, "https://fixture.invalid/v1", SECRET)
                          for alias in ("model-one", "model-two")], "model-one")


def verify(registry, alias):
    registry.mark_verified(alias)


class StubAgent:
    def __init__(self, outcome="ok", worker=None):
        self.context = []
        self.closed = False
        self.outcome, self.worker = outcome, worker

    def checkpoint_context(self):
        return list(self.context)

    def restore_context(self, saved):
        self.context[:] = saved

    def ask(self, prompt, *, model_id=None):
        self.context.append(prompt)
        if self.worker:
            self.worker()
        return TurnResult(" | ".join(self.context), model_id, self.outcome, 5, (),
                          Usage(4, 2, 6), 1, ToolIO())

    def close(self):
        self.closed = True


def _real_agent_with_fixture(registry):
    class LocalModel:
        def complete(self, messages, _tools, *, timeout):
            if any(m["role"] == "tool" for m in messages):
                return ModelReply("This model draft is not a fact source: 999.", finish_reason="stop")
            return ModelReply(calls=(ToolCall("fixture", "query_by_store", '{"store":"海星门店"}'),),
                              finish_reason="tool_calls")

        def close(self):
            pass

    rows = [{"store": "海星门店", "contract_number": "A100", "ledger_container_number": "ZZZZ0000000",
             "sku": "00123", "product_name": "本地假货品", "quantity": 7, "quantity_unit": "CTN"}]
    return LogisticsAgent(registry, client_factory=lambda _profile: LocalModel(),
                          intent_resolver=preclassified_business,
                          tool_factory=lambda: LogisticsToolSession(reader=lambda: rows),
                          capture_evidence=True)


class BackendApiTests(unittest.TestCase):
    def http(self, *, agent=None, verifier=None, registry_factory=whitelist, peer="127.0.0.1", **options):
        agent = agent or (lambda _: StubAgent())
        verifier = verifier or Mock(side_effect=verify)
        client = TestClient(create_app(registry_factory=registry_factory, agent_factory=agent, verifier=verifier,
                                       store_options=options),
                            base_url="http://127.0.0.1:8000", client=(peer, 50810))
        self.enterContext(client)
        return client, verifier

    def session(self, http, **body):
        response = http.post("/api/sessions", json=body)
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def ask(self, http, session_id, message, **fields):
        return http.post("/api/chat", json={"session_id": session_id, "message": message, **fields})

    def test_health_and_models_are_local_and_do_not_probe(self):
        http, probe = self.http()
        self.assertEqual(http.get("/health").json()["session_storage"], "memory")
        response = http.get("/api/models")
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["default_model_id"], "model-one")
        self.assertEqual([m["id"] for m in data["models"]], ["model-one", "model-two"])
        self.assertFalse(any(m["verified"] for m in data["models"]))
        self.assertNotIn("base_url", response.text)
        self.assertNotIn(SECRET, response.text)
        probe.assert_not_called()

    def test_session_create_list_get_delete(self):
        http, probe = self.http()
        a = self.session(http, title="仓储查询")
        b = http.post("/api/sessions")
        self.assertEqual(b.status_code, 201)
        self.assertEqual(len(http.get("/api/sessions").json()["sessions"]), 2)
        self.assertFalse(any("turns" in x for x in http.get("/api/sessions").json()["sessions"]))
        detail = http.get("/api/sessions/" + a["id"]).json()
        self.assertEqual((detail["title"], detail["turns"], detail["turn_count"]), ("仓储查询", [], 0))
        removed = http.delete("/api/sessions/" + a["id"])
        self.assertEqual((removed.status_code, removed.content), (204, b""))
        bad = http.get("/api/sessions/" + a["id"])
        self.assertEqual((bad.status_code, bad.json()["error"]["code"]), (404, "session_not_found"))
        probe.assert_not_called()

    def test_separate_sessions_multi_turn_and_whitelisted_switch(self):
        http, probe = self.http()
        a = self.session(http)["id"]
        b = self.session(http)["id"]
        self.assertEqual(self.ask(http, a, "only-A").status_code, 200)
        first_b = self.ask(http, b, "only-B")
        self.assertEqual(first_b.json()["text"], "only-B")
        follow = self.ask(http, a, "follow-up", model_id="model-two")
        self.assertEqual(follow.status_code, 200, follow.text)
        self.assertEqual(follow.json()["text"], "only-A | follow-up")
        self.assertEqual(follow.json()["model_id"], "model-two")
        detail = http.get("/api/sessions/" + a).json()
        self.assertEqual(detail["model_id"], "model-two")
        self.assertEqual([t["prompt"] for t in detail["turns"]], ["only-A", "follow-up"])
        self.assertEqual(http.get("/api/sessions/" + b).json()["model_id"], "model-one")
        self.assertEqual([x.args[1] for x in probe.call_args_list], ["model-one", "model-two"])
        self.assertEqual(follow.json()["usage"]["total_tokens"], 6)

    def test_validation_does_not_echo_key_and_model_whitelist_is_enforced(self):
        http, probe = self.http()
        a = self.session(http)["id"]
        for fields in ({"api_key": SECRET}, {"base_url": "https://example.com"},
                       {"model_id": "https://example.com/model"}, {SECRET: SECRET}):
            response = self.ask(http, a, "message", **fields)
            self.assertEqual(response.status_code, 422, response.text)
            self.assertNotIn(SECRET, response.text)
        unlisted = self.ask(http, a, "message", model_id="unlisted")
        self.assertEqual((unlisted.status_code, unlisted.json()["error"]["code"]), (422, "model_not_allowed"))
        self.assertEqual(self.ask(http, a, "  ").status_code, 422)
        self.assertEqual(self.ask(http, a, "x" * 3001).status_code, 422)
        self.assertEqual(self.ask(http, "invalid", "message").status_code, 422)
        self.assertEqual(self.ask(http, str(uuid4()), "message").status_code, 404)
        self.assertEqual(http.post("/api/chat", content=b"x" * 65537).status_code, 413)
        self.assertEqual(http.post("/api/chat", content=b"{}").status_code, 415)
        probe.assert_not_called()

    def test_prompt_and_title_credentials_are_not_stored(self):
        http, _ = self.http()
        s = self.session(http, title="title " + SECRET)
        answer = self.ask(http, s["id"], "message " + SECRET)
        self.assertEqual(answer.status_code, 200)
        for data in (json.dumps(s), answer.text, http.get("/api/sessions/" + s["id"]).text):
            self.assertNotIn(SECRET, data)

    def test_failed_model_probe_is_sanitized_and_does_not_create_messages(self):
        broken = Mock(side_effect=LLMError("auth", SECRET, status=403))
        http, _ = self.http(verifier=broken)
        session_id = self.session(http)["id"]
        for _ in range(2):
            response = self.ask(http, session_id, "hello")
            self.assertEqual((response.status_code, response.json()["error"]["code"]),
                             (503, "model_verification_failed"))
            self.assertNotIn(SECRET, response.text)
        broken.assert_called_once()
        self.assertFalse(http.get("/api/sessions/" + session_id).json()["turns"])

    def test_agent_timeout_tool_and_model_errors_have_http_semantics(self):
        for outcome, code in (("timeout", 504), ("tool_error", 502), ("llm_error", 502)):
            with self.subTest(outcome=outcome):
                fake = StubAgent(outcome=outcome)
                http, _ = self.http(agent=lambda _: fake)
                session_id = self.session(http)["id"]
                self.assertEqual(self.ask(http, session_id, "attempt").status_code, code)
                self.assertEqual(http.get("/api/sessions/" + session_id).json()["turns"], [])
                self.assertEqual(fake.context, [])

    def test_http_deadline_keeps_session_busy_until_worker_returns(self):
        release = Event()
        fake = StubAgent(worker=lambda: release.wait(2))
        http, _ = self.http(agent=lambda _: fake, request_timeout=0.05)
        self.addCleanup(release.set)
        session_id = self.session(http)["id"]
        try:
            resp = self.ask(http, session_id, "timed-out")
            self.assertEqual(resp.status_code, 504, resp.text)
            detail = http.get("/api/sessions/" + session_id).json()
            self.assertEqual((detail["busy"], detail["turns"]), (True, []))
            self.assertEqual(self.ask(http, session_id, "second").status_code, 409)
            self.assertEqual(http.delete("/api/sessions/" + session_id).status_code, 409)
        finally:
            release.set()

    def test_local_origin_and_peer_guards(self):
        http, _ = self.http()
        for headers in ({"host": "foreign.invalid"}, {"origin": "https://foreign.invalid"}):
            self.assertEqual(http.get("/health", headers=headers).status_code, 403)
        self.assertEqual(http.get("/health", headers={"origin": "http://127.0.0.1:8000"}).status_code, 200)
        other_peer, _ = self.http(peer="192.0.2.11")
        self.assertEqual(other_peer.get("/health").status_code, 403)

    def test_missing_model_configuration_does_not_break_health(self):
        http, _ = self.http(registry_factory=Mock(side_effect=ModelConfigError(SECRET)))
        self.assertEqual(http.get("/health").json()["status"], "degraded")
        unconfigured = http.get("/api/models")
        self.assertEqual(unconfigured.status_code, 503)
        self.assertNotIn(SECRET, unconfigured.text)

    def test_real_runtime_fixture_returns_discriminated_products_without_using_model_draft(self):
        http, _ = self.http(agent=_real_agent_with_fixture)
        session_id = self.session(http)["id"]
        response = self.ask(http, session_id, "查询海星门店的商品明细")
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        output_types = {b["type"] for b in data["blocks"]}
        self.assertIn("products", output_types)
        self.assertIn("00123", response.text)
        self.assertNotIn("999", response.text)
        schema = json.dumps(http.get("/openapi.json").json())
        self.assertIn("discriminator", schema)
        for name in ("products", "timeline", "eta_history", "container", "ais"):
            self.assertIn(name, schema)


if __name__ == "__main__":
    unittest.main()
