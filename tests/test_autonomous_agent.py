import json
import unittest
from collections import deque
from types import SimpleNamespace

from agent_loop import Limits, LogisticsAgent
from agent_tools import ToolIO
from agent_response import prepare_draft
from agent_evidence import EvidenceCatalog
from llm_client import LLMError, ModelReply, ToolCall


AGG = "aggregate_records"
QUERY = "query_records"


def call(n, name, args):
    return ModelReply(calls=(ToolCall("call_" + str(n), name, json.dumps(args)),))


def final(answer, views=()):
    return ModelReply(text=json.dumps({"answer": answer, "views": list(views)}))


def author_context(messages):
    notes = messages[-1]["content"].split("\n", 1)[1]
    return json.JSONDecoder().raw_decode(notes)[0]


def fact(messages, label, *, result=-1):
    receipts = author_context(messages)["observations"]
    return str(receipts[result]["values"][label])


def public_answer(answer):
    return ModelReply(text=json.dumps({"basis": "general", "answer": answer}))


READY = ModelReply(text="READY")


class Tools:
    def __init__(self, outcomes=()):
        self.seen = []
        self.outcomes = deque(outcomes)
        self.cancelled = False

    def query_context(self):
        return {"data_status": "ok", "sources": [{"purpose": "tracker", "available_fields": ["container_number"]}]}

    def can_track_container(self, number):
        return False

    def execute_query(self, name, args):
        self.seen.append((name, args))
        answer = self.outcomes.popleft()
        if isinstance(answer, Exception):
            raise answer
        return answer

    def execute(self, name, value=None):
        self.seen.append((name, value))
        raise AssertionError("unexpected external HTTP request")

    def response_metadata(self, _name, _result):
        return {}

    def stats(self):
        return ToolIO()

    def cancel(self):
        self.cancelled = True


class Model:
    def __init__(self, replies):
        self.queue = deque(replies)
        self.requests = []
        self.closed = False

    def complete(self, messages, tools, *, timeout):
        self.requests.append((list(messages), list(tools)))
        reply = self.queue.popleft()
        if isinstance(reply, Exception):
            raise reply
        return reply(messages, tools) if callable(reply) else reply

    def close(self):
        self.closed = True


def agg(n=2):
    return {"data_status": "ok", "scope": "all", "metric": "distinct_count", "field": "container_number", "value": n,
            "matched_rows": n, "values": ["ABCU1234567", "WXYZ1234567"][:n]}


class AdaptiveLoopTests(unittest.TestCase):
    def start(self, replies, outcomes=(), *, limits=None):
        tools = Tools(outcomes)
        model = Model(replies)
        profile = SimpleNamespace(api_key="local-test-key", id="configured-model")
        registry = SimpleNamespace(default_id=profile.id, select=lambda model_id: profile)
        agent = LogisticsAgent(registry, client_factory=lambda _: model, tool_factory=lambda: tools,
                               capture_evidence=True, autonomous=True, limits=limits,
                               intent_resolver=lambda *_a, **_k: self.fail("old intent gate executed"))
        self.addCleanup(agent.close)
        return agent, tools, model

    def test_public_knowledge_no_business_tool_or_business_history(self):
        a, tools, m = self.start([public_answer("ETA is an estimate; ATA is the actual arrival.")])
        result = a.ask("What is the difference between ETA and ATA?")
        self.assertEqual(result.text, "ETA is an estimate; ATA is the actual arrival.")
        self.assertEqual(result.presentation, ())
        self.assertEqual(result.llm_requests, 1)
        self.assertEqual(tools.seen, [])
        self.assertTrue(m.closed and tools.cancelled)

    def test_count_model_prose_without_eager_results_or_transport(self):
        a, tools, _ = self.start([
            call(1, AGG, {"field": "container_number", "metric": "distinct_count"}),
            READY, lambda m, _: final("Across the imported sheets, we have " + fact(m, "distinct_count.container_number") +
                               " distinct containers."),
        ], [agg()])
        result = a.ask("How many distinct boxes do we handle?")
        self.assertEqual(result.text, "Across the imported sheets, we have 2 distinct containers.")
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.presentation, ())
        self.assertEqual([item[0] for item in tools.seen], [AGG])

    def test_failed_tool_does_not_stop_alternate_query(self):
        a, tools, _ = self.start([
            call(1, QUERY, {"fields": ["container_number"]}),
            call(2, AGG, {"field": "container_number", "metric": "distinct_count"}),
            READY, lambda m, _: final("I verified " + fact(m, "distinct_count.container_number") + " containers."),
        ], [RuntimeError("not for outbound logs"), agg(1)])
        result = a.ask("How many containers?")
        self.assertEqual(result.text, "I verified 1 containers.")
        self.assertEqual([t.status for t in result.calls], ["internal_error", "ok"])
        self.assertEqual(len(tools.seen), 2)

    def test_unsupported_direct_assertion_can_correct_using_tools(self):
        a, _, _ = self.start([
            final("I verified that your ledger has been imported."),
            call(1, AGG, {"field": "container_number", "metric": "distinct_count"}),
            READY, lambda m, _: final("There are " + fact(m, "distinct_count.container_number") + " containers."),
        ], [agg()])
        result = a.ask("How many boxes are listed?")
        self.assertEqual(result.text, "There are 2 containers.")
        self.assertNotIn("has been imported", result.text)
        self.assertEqual(result.llm_requests, 4)

    def test_reuses_execution_key_without_a_second_query_or_fact_set(self):
        params = {"field": "container_number", "metric": "distinct_count"}
        a, tools, _ = self.start([
            call(1, AGG, params), call(2, AGG, params),
            READY, lambda m, _: final(fact(m, "distinct_count.container_number") + " distinct containers."),
        ], [agg(1)])
        result = a.ask("Give me the count.")
        self.assertEqual(len(tools.seen), 1)
        self.assertEqual(len(result.observations), 1)
        self.assertTrue(result.calls[1].result["reused"])

    def test_provenance_conflict_cannot_trigger_external_sandbox_call(self):
        a, tools, _ = self.start([
            call(1, "track_container", {"container_number": "ZZZZ0000000"}),
            READY, final("I did not verify the position. Check the import for conflicting data."),
        ])
        result = a.ask("Track ZZZZ0000000.")
        self.assertEqual(result.calls[0].status, "ambiguous_container")
        self.assertEqual(tools.seen, [])

    def test_questions_do_not_expose_previous_workspace_ids_automatically(self):
        def public(messages, _):
            self.assertNotIn("ABCU1234567", repr(messages))
            self.assertTrue(messages[-1]["content"].endswith("What does POL stand for?"))
            return public_answer("POL stands for Port of Loading.")

        a, tools, _ = self.start([
            call(1, AGG, {"field": "container_number", "metric": "distinct_count"}),
            READY, ModelReply(text="Two distinct containers."), public,
        ], [agg()])
        a.ask("How many distinct containers do we have?")
        result = a.ask("What does POL stand for?")
        self.assertEqual(result.text, "POL stands for Port of Loading.")
        self.assertEqual(result.calls, ())
        self.assertEqual(len(tools.seen), 1)

    def test_assistant_can_recover_follow_up_scope_on_demand(self):
        def get_scope(messages, _):
            proof = json.loads(messages[-1]["content"])
            self.assertEqual(proof["scope_selectors_not_current_evidence"][0]["containers"],
                             ["ABCU1234567", "WXYZ1234567"])
            return call(3, QUERY, {"fields": ["sku"], "filters": [
                {"field": "container_number", "op": "eq", "value": "WXYZ1234567"}]})

        a, tools, _ = self.start([
            call(1, AGG, {"field": "container_number", "metric": "distinct_count"}),
            READY, ModelReply(text="The count is two."), call(2, "recall_recent_scope", {}), get_scope,
            READY, ModelReply(text="The second box has SKU 0019."),
        ], [agg(), {"data_status": "ok", "records": [{"sku": "0019"}],
                    "projection": ["sku"]}])
        a.ask("How many distinct containers do we have?")
        result = a.ask("What is in the second box?")
        self.assertEqual(result.text, "The second box has SKU 0019.")
        self.assertEqual([t.name for t in result.calls], ["recall_recent_scope", QUERY])
        self.assertEqual(len(tools.seen), 2)

    def test_failed_rewrite_delivers_only_previously_validated_part(self):
        def author(messages, tools):
            self.assertEqual([t["function"]["name"] for t in tools], ["present_answer"])
            self.assertNotIn("arrive tomorrow", str(messages))
            return call(2, "present_answer", {"answer": "I verified two distinct containers.\n\nThey arrive 2035-09-01.", "views": []})
        a, _, _ = self.start([
            call(1, AGG, {"field": "container_number", "metric": "distinct_count"}),
            ModelReply(text="They arrive tomorrow."), author,
        ], [agg()])
        result = a.ask("How many boxes do we have, and what is the ETA?")
        self.assertEqual(result.text, "I verified two distinct containers.")
        self.assertEqual(result.status, "partial")

    def test_operational_identifiers_are_checked_but_not_natural_presentation(self):
        catalog = EvidenceCatalog()
        receipt = catalog.add(AGG, {}, agg(1))
        for raw in ("One box. Definitions: 40HQ is a 40-foot container.",
                    '{"answer":"One box.","views":[{"result_id":"r9","type":"ais"}]}'):
            draft = prepare_draft(raw, catalog, [receipt], "One box?", language="en", clean=lambda x: x)
            self.assertFalse(draft.unsupported)
            self.assertEqual(draft.suggestions, ())
        draft = prepare_draft("One box, ABCU1111111.", catalog, [receipt], "One box?",
                              language="en", clean=lambda x: x)
        self.assertEqual(draft.unsupported, {0})

    def test_mixed_text_can_contain_validated_scope_without_a_citation(self):
        a, _, _ = self.start([
            call(1, AGG, {"field": "container_number", "metric": "distinct_count"}),
            READY, ModelReply(text="In shipping, a 40HQ is a 40-foot high cube. The ledger contains two distinct boxes."),
        ], [agg()])
        result = a.ask("What does 40HQ mean, and how many different boxes are in my file?")
        self.assertIn("40-foot", result.text)
        self.assertIn("two distinct boxes", result.text)

    def test_store_search_then_public_carrier_eta_and_iso_day_output(self):
        rows = {"data_status": "ok", "projection": ["store_name", "container_number"], "records": [
            {"store_name": "Mock East", "container_number": "ZZZZ0000000"}]}
        a, tools, _ = self.start([
            call(1, QUERY, {"fields": ["store_name", "container_number"], "filters": [
                {"field": "store", "op": "contains", "value": "Mock East"}]}),
            call(2, "get_eta", {"container_number": "ZZZZ0000000"}),
            READY, ModelReply(text="Mock East’s container has a Sandbox ETA of 2027-11-03 at 18:00 UTC."),
        ], [rows])
        tools.can_track_container = lambda _: True

        def fresh(name, number):
            tools.seen.append((name, number))
            return {"data_status": "ok", "source": "Safecube Sandbox", "simulated": True,
                    "requested_number": number, "sandbox_query_number": number,
                    "eta": {"time": "2027-11-03T18:00:00Z", "source": "carrier_event"}}

        tools.execute = fresh
        result = a.ask("What is the latest ETA for Mock East?")
        self.assertEqual([name for name, _ in tools.seen], [QUERY, "get_eta"])
        self.assertIn("2027-11-03 at 18:00 UTC", result.text)
        self.assertIn("simulated", result.text)
        self.assertEqual(result.status, "ok")

    def test_ambiguous_text_candidates_do_not_authorize_external_identifier(self):
        rows = {"data_status": "ok", "projection": ["container_number"], "records": [
            {"container_number": "ZZZZ0000000"}],
            "text_discovery": [{"field": "store", "ambiguous": True, "candidate_count": 2,
                                "candidates": [{"store_name": "North East"}, {"store_name": "North West"}]}]}
        a, tools, _ = self.start([
            call(1, QUERY, {"fields": ["container_number"], "filters": [
                {"field": "store", "op": "contains", "value": "North"}]}),
            call(2, "get_eta", {"container_number": "ZZZZ0000000"}),
            READY, ModelReply(text="Which North location did you mean: North East or North West?"),
        ], [rows])
        result = a.ask("When will my North store get its container?")
        self.assertEqual(result.calls[1].status, "unverified_container")
        self.assertEqual([name for name, _ in tools.seen], [QUERY])

    def test_local_only_veto_does_not_use_carrier_even_for_explicit_box(self):
        a, tools, _ = self.start([
            call(1, "get_eta", {"container_number": "ZZZZ0000000"}),
            READY, ModelReply(text="No external shipment request was made."),
        ])
        result = a.ask("Use only local records for ZZZZ0000000.")
        self.assertEqual(result.calls[0].status, "external_declined")
        self.assertEqual(tools.seen, [])

    def test_spent_tool_budget_reserves_fresh_synthesis(self):
        def author(messages, tools):
            self.assertEqual([t["function"]["name"] for t in tools], ["present_answer"])
            self.assertNotIn("tool", [row["role"] for row in messages])
            self.assertIn("observations", messages[-1]["content"])
            return ModelReply(text="There are 2 distinct containers.")
        a, tools, _ = self.start([
            call(1, AGG, {"field": "container_number", "metric": "distinct_count"}),
            author,
        ], [agg()], limits=Limits(tool_rounds=1, tool_calls=1))
        result = a.ask("How many boxes?")
        self.assertEqual(result.text, "There are 2 distinct containers.")
        self.assertEqual(result.status, "ok")
        self.assertEqual(len(tools.seen), 1)

    def test_native_handoff_author_sees_only_selected_current_receipt(self):
        retrieve = {"field": "container_number", "metric": "distinct_count"}

        def handoff(messages, tools):
            self.assertIn("answer_from", [spec["function"]["name"] for spec in tools])
            return call(3, "answer_from", {"receipts": ["r2"]})

        def author(messages, tools):
            self.assertEqual(tools, [])
            report = author_context(messages)
            self.assertEqual([p["result_id"] for p in report["observations"]], ["r2"])
            self.assertNotIn("private-file", str(report))
            return ModelReply(text="Two distinct containers.")

        a, tools, _ = self.start([call(1, "inspect_data_sources", {}), call(2, AGG, retrieve), handoff, author],
                                [{"data_status": "ok", "sources": [{"name": "private-file.csv"}]}, agg()])
        result = a.ask("How many containers?")
        self.assertEqual(result.text, "Two distinct containers.")
        self.assertEqual([n for n, _ in tools.seen], ["inspect_data_sources", AGG])
        self.assertEqual(result.llm_requests, 4)

    def test_new_turn_does_not_advertise_unusable_carrier_or_history(self):
        def respond(messages, tools):
            names = {spec["function"]["name"] for spec in tools}
            self.assertNotIn("recall_recent_scope", names)
            self.assertNotIn("get_eta", names)
            self.assertIn("lookup_shipment_scope", names)
            return public_answer("Good morning!")
        a, _, _ = self.start([respond])
        self.assertEqual(a.ask("Hello").text, "Good morning!")

    def test_no_retry_on_forbidden(self):
        a, _, m = self.start([LLMError("auth", "Forbidden", status=403, code="AccessDenied")])
        result = a.ask("hi")
        self.assertEqual(len(m.requests), 1)
        self.assertEqual((result.status, result.llm_http_status, result.llm_error_code),
                         ("llm_error", 403, "AccessDenied"))
