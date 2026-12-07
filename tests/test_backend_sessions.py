"""Local tests for isolating blocking Agent calls and public in-memory transcripts."""

import asyncio
from datetime import timezone
from threading import Event
from types import SimpleNamespace
import unittest
from uuid import UUID, uuid4

from backend_sessions import (
    SessionBusy, SessionCapacity, SessionNotFound, SessionStore, SessionStoreClosed, SessionTimedOut,
)


class FakeAgent:
    def __init__(self, *, hook=None):
        self.hook = hook
        self.context = []
        self.closed = Event()
        self.calls = []

    def checkpoint_context(self):
        return tuple(self.context)

    def restore_context(self, previous):
        self.context[:] = previous

    def ask(self, prompt, *, model_id):
        self.calls.append((prompt, model_id))
        prior = tuple(self.context)
        self.context.append(prompt)
        status = self.hook(prompt) if self.hook else "ok"
        return SimpleNamespace(text=f"{prompt} | prior={','.join(prior)}", model_id=model_id,
                               status=status or "ok", observations=("raw fixture",))

    def close(self):
        self.closed.set()


async def until(predicate, *, timeout=2):
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.005)


class SessionTests(unittest.IsolatedAsyncioTestCase):
    def make(self, **kwargs):
        agents = []
        hook = kwargs.pop("hook", None)

        def factory():
            a = FakeAgent(hook=hook)
            agents.append(a)
            return a

        store = SessionStore(factory, **kwargs)
        self.addAsyncCleanup(store.aclose)
        return store, agents

    async def test_independent_context_switch_and_text_only_transcript(self):
        verified = []
        store, agents = self.make(ensure_model=verified.append)
        a, b = store.create("default", "one"), store.create("default", "two")
        self.assertNotEqual(a.id, b.id)
        self.assertEqual(store.get(UUID(a.id)).created_at.tzinfo, timezone.utc)
        self.assertEqual(agents, [])  # administrative reads do not invoke the Agent
        oa, ob = await asyncio.gather(store.chat(a.id, "A"), store.chat(b.id, "B"))
        self.assertEqual(oa.turn.text, "A | prior=")
        self.assertEqual(ob.turn.text, "B | prior=")
        later = await store.chat(a.id, "again", model_id="alternative")
        self.assertEqual(later.turn.text, "again | prior=A")
        self.assertEqual(later.session.model_id, "alternative")
        self.assertEqual(store.get(b.id).model_id, "default")
        self.assertEqual(verified.count("default"), 2)
        self.assertIn("alternative", verified)
        self.assertFalse(hasattr(later.session.turns[-1], "observations"))
        self.assertEqual(later.session.turns[-1].response, "again | prior=A")
        self.assertEqual(later.session.turn_count, 2)

    async def test_competing_turn_delete_and_global_worker_bounds(self):
        started, unblock = Event(), Event()

        def hook(_):
            started.set()
            unblock.wait(2)

        store, _ = self.make(hook=hook, max_parallel=1)
        first, second = store.create("m"), store.create("m")
        run = asyncio.create_task(store.chat(first.id, "block"))
        try:
            await until(started.is_set)
            self.assertTrue(store.get(first.id).busy)
            self.assertFalse(store.get(second.id).busy)
            with self.assertRaises(SessionBusy):
                await store.chat(first.id, "compete")
            with self.assertRaises(SessionBusy):
                store.delete(first.id)
            with self.assertRaises(SessionCapacity):
                await store.chat(second.id, "would queue")
        finally:
            unblock.set()
        await run
        self.assertFalse(store.get(first.id).busy)
        store.delete(first.id)
        with self.assertRaises(SessionNotFound):
            store.get(first.id)

    async def test_http_deadline_discards_work_but_preserves_old_context_after_worker_stops(self):
        started, unblock = Event(), Event()

        def hook(prompt):
            if prompt == "timed":
                started.set()
                unblock.wait(2)

        store, agents = self.make(hook=hook, request_timeout=0.075)
        sid = store.create("m").id
        await store.chat(sid, "keep")
        try:
            with self.assertRaises(SessionTimedOut):
                await store.chat(sid, "timed", model_id="do-not-commit")
            self.assertTrue(started.is_set())
            self.assertTrue(store.get(sid).busy)
            self.assertEqual(store.get(sid).model_id, "m")
            self.assertEqual(store.get(sid).turn_count, 1)
            with self.assertRaises(SessionBusy):
                await store.chat(sid, "blocked")
        finally:
            unblock.set()
        await until(lambda: not store.get(sid).busy)
        self.assertEqual(agents[0].context, ["keep"])
        following = await store.chat(sid, "next")
        self.assertEqual(following.turn.text, "next | prior=keep")
        self.assertEqual([t.prompt for t in following.session.turns], ["keep", "next"])

    async def test_cancelling_waiter_releases_session_only_after_worker_finishes(self):
        started, unblock = Event(), Event()

        def hook(_):
            started.set()
            unblock.wait(2)

        store, agents = self.make(hook=hook)
        sid = store.create("m").id
        task = asyncio.create_task(store.chat(sid, "cancel"))
        try:
            await until(started.is_set)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertTrue(store.get(sid).busy)
        finally:
            unblock.set()
        await until(lambda: not store.get(sid).busy)
        self.assertEqual(agents[0].context, [])
        self.assertEqual(store.get(sid).turns, ())

    async def test_timed_out_model_probe_never_starts_agent_turn(self):
        verifying, unblock = Event(), Event()

        def ensure_model(_):
            verifying.set()
            unblock.wait(2)

        store, agents = self.make(ensure_model=ensure_model, request_timeout=0.075)
        sid = store.create("m").id
        try:
            with self.assertRaises(SessionTimedOut):
                await store.chat(sid, "queued behind model verification")
            self.assertTrue(verifying.is_set())
            self.assertTrue(store.get(sid).busy)
        finally:
            unblock.set()
        await until(lambda: not store.get(sid).busy)
        self.assertEqual(agents, [])
        self.assertEqual(store.get(sid).turns, ())

    async def test_returned_agent_failure_and_exception_rollback(self):
        class DownstreamFailure(Exception):
            pass

        def hook(prompt):
            if prompt == "raise":
                raise DownstreamFailure()
            return prompt if prompt in {"timeout", "llm_error", "tool_error"} else "ok"

        store, agents = self.make(hook=hook)
        sid = store.create("m").id
        await store.chat(sid, "keep")
        for failure in ("timeout", "llm_error", "tool_error"):
            out = await store.chat(sid, failure, model_id="failing")
            self.assertEqual(out.turn.status, failure)
            self.assertEqual(out.session.model_id, "m")
            self.assertEqual(out.session.turn_count, 1)
        with self.assertRaises(DownstreamFailure):
            await store.chat(sid, "raise")
        self.assertEqual(agents[0].context, ["keep"])
        self.assertFalse(store.get(sid).busy)

    async def test_idle_expiry_deletion_and_turn_retention(self):
        current = [4.0]
        store, agents = self.make(clock=lambda: current[0], max_turns=2, max_sessions=1, idle_ttl_seconds=10)
        sid = store.create("m").id
        with self.assertRaises(SessionCapacity):
            store.create("m")
        with self.assertRaises(SessionNotFound):
            store.get(str(uuid4()))
        for word in ("one", "two", "three"):
            await store.chat(sid, word)
        self.assertEqual([t.prompt for t in store.get(sid).turns], ["two", "three"])
        current[0] = 14
        self.assertEqual(store.list(), [])
        self.assertTrue(agents[0].closed.is_set())
        self.assertNotEqual(store.create("m").id, sid)

    async def test_shutdown_busy_worker_defers_close_and_is_bounded(self):
        started, unblock = Event(), Event()

        def hook(_):
            started.set()
            unblock.wait(3)

        store, agents = self.make(hook=hook, shutdown_grace_seconds=0.01)
        sid = store.create("m").id
        task = asyncio.create_task(store.chat(sid, "busy"))
        try:
            await until(started.is_set)
            await asyncio.wait_for(store.aclose(), timeout=0.4)
            self.assertFalse(agents[0].closed.is_set())
            with self.assertRaises(SessionStoreClosed):
                store.create("m")
        finally:
            unblock.set()
        with self.assertRaises(SessionStoreClosed):
            await task
        await until(agents[0].closed.is_set)

    async def test_redacts_input_and_titles_before_history(self):
        literal = "sk-ftd7__somethingsecret"
        store, agents = self.make()
        view = store.create("m", literal)
        turn = await store.chat(view.id, f"show {literal}")
        self.assertEqual(view.title, "[redacted]")
        self.assertEqual(agents[0].calls[0][0], "show [redacted]")
        self.assertNotIn(literal, turn.session.turns[0].response)


if __name__ == "__main__":
    unittest.main()
