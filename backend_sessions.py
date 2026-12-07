"""Bounded in-process sessions and async bridge to the blocking logistics Agent."""

from __future__ import annotations

import asyncio
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
import math
import re
from threading import Event, RLock
import time
from typing import TYPE_CHECKING, Callable
from uuid import UUID, uuid4

if TYPE_CHECKING:
    from agent_loop import LogisticsAgent, TurnResult


class SessionError(Exception):
    """Base class for stable, client-safe session failures."""


class SessionNotFound(SessionError):
    pass


class SessionBusy(SessionError):
    pass


class SessionCapacity(SessionError):
    pass


class SessionTimedOut(SessionError):
    pass


class SessionStoreClosed(SessionError):
    pass


@dataclass(frozen=True, slots=True)
class SessionTurn:
    prompt: str
    response: str
    model_id: str
    status: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class SessionView:
    id: str
    title: str | None
    model_id: str
    created_at: datetime
    updated_at: datetime
    busy: bool
    turns: tuple[SessionTurn, ...]

    @property
    def turn_count(self) -> int:
        return len(self.turns)


@dataclass(frozen=True, slots=True)
class SessionChat:
    session: SessionView
    turn: TurnResult


_UNAVAILABLE = object()
_FAILED_TURN_STATUSES = frozenset({"timeout", "llm_error", "tool_error"})
_CREDENTIAL_FORM = re.compile(r"(?i)\b(?:sk-[\w.-]{8,}|bearer\s+[\w.-]{8,})")
_TRANSCRIPT_MAX_CHARS = 24_000


@dataclass(slots=True)
class _Operation:
    abandoned: Event = field(default_factory=Event)
    future: Future | None = None
    agent: LogisticsAgent | None = None
    checkpoint: object = _UNAVAILABLE


@dataclass(slots=True)
class _Session:
    id: str
    title: str | None
    model_id: str
    created_at: datetime
    updated_at: datetime
    idle_since: float
    turns: deque[SessionTurn]
    agent: LogisticsAgent | None = None
    operation: _Operation | None = None


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _default_sanitize(value: str) -> str:
    return _CREDENTIAL_FORM.sub("[redacted]", value)


def _close_agent(agent: LogisticsAgent | None) -> None:
    if agent is not None:
        try:
            # LogisticsAgent.close() releases its tool executor without a blocking wait.
            agent.close()
        except Exception:
            # Shutdown must keep releasing other sessions. No provider exception text is exposed.
            pass


def _observe_async_failure(future: asyncio.Future) -> None:
    if not future.cancelled():
        future.exception()


class SessionStore:
    """Own one lazily instantiated Agent per session; reject competing chat/delete.

    One bounded worker pool handles blocking calls. A timed-out or cancelled HTTP
    operation remains busy until its running worker returns, then restores the
    original conversational checkpoint. This is not cancellation of a provider
    request or rollback of a tool's local ETA observation. Only accepted chat
    replies are added to the bounded, text-only in-memory transcript.
    """

    def __init__(
        self,
        agent_factory: Callable[[], LogisticsAgent],
        *,
        ensure_model: Callable[[str], None] | None = None,
        sanitize: Callable[[str], str] | None = None,
        max_sessions: int = 128,
        max_turns: int = 30,
        max_parallel: int = 4,
        idle_ttl_seconds: float = 3600,
        request_timeout: float = 90,
        shutdown_grace_seconds: float = 2,
        clock: Callable[[], float] = time.monotonic,
        utc_now: Callable[[], datetime] = _utc_now,
    ):
        for value in (max_sessions, max_turns, max_parallel):
            if type(value) is not int or value < 1:
                raise ValueError("Session and worker limits must be positive integers.")
        for value in (idle_ttl_seconds, request_timeout, shutdown_grace_seconds):
            if type(value) not in (int, float) or not math.isfinite(value):
                raise ValueError("Session durations must be finite.")
        if idle_ttl_seconds <= 0 or request_timeout <= 0 or shutdown_grace_seconds < 0:
            raise ValueError("Invalid session or shutdown duration.")
        self._agent_factory = agent_factory
        self._ensure_model = ensure_model
        self._sanitize = sanitize or _default_sanitize
        self._max_sessions = max_sessions
        self._max_turns = max_turns
        self._max_parallel = max_parallel
        self._idle_ttl = idle_ttl_seconds
        self._request_timeout = request_timeout
        self._shutdown_grace = shutdown_grace_seconds
        self._clock = clock
        self._utc_now = utc_now
        self._sessions: dict[str, _Session] = {}
        self._lock = RLock()
        self._pool = ThreadPoolExecutor(max_workers=max_parallel, thread_name_prefix="backend-agent")
        self._in_flight = 0
        self._closed = False

    def _ensure_open(self) -> None:
        if self._closed:
            raise SessionStoreClosed("Session service is shutting down.")

    def _expire_idle_locked(self) -> None:
        now = self._clock()
        expired = [key for key, session in self._sessions.items()
                   if session.operation is None and now - session.idle_since >= self._idle_ttl]
        for key in expired:
            _close_agent(self._sessions.pop(key).agent)

    def _find_locked(self, session_id: str | UUID) -> _Session:
        try:
            return self._sessions[str(session_id)]
        except KeyError:
            raise SessionNotFound("Session not found or expired.") from None

    @staticmethod
    def _view(session: _Session) -> SessionView:
        return SessionView(
            id=session.id, title=session.title, model_id=session.model_id, created_at=session.created_at,
            updated_at=session.updated_at, busy=session.operation is not None, turns=tuple(session.turns),
        )

    def create(self, model_id: str, title: str | None = None) -> SessionView:
        title = self._sanitize(title) if title is not None else None
        with self._lock:
            self._ensure_open()
            self._expire_idle_locked()
            if len(self._sessions) >= self._max_sessions:
                raise SessionCapacity("Session capacity reached; delete an idle session and retry.")
            now = self._utc_now()
            state = _Session(str(uuid4()), title, model_id, now, now, self._clock(), deque(maxlen=self._max_turns))
            self._sessions[state.id] = state
            return self._view(state)

    def get(self, session_id: str | UUID) -> SessionView:
        with self._lock:
            self._ensure_open()
            self._expire_idle_locked()
            return self._view(self._find_locked(session_id))

    def list(self) -> list[SessionView]:
        with self._lock:
            self._ensure_open()
            self._expire_idle_locked()
            states = sorted(self._sessions.values(), key=lambda x: (x.updated_at, x.created_at), reverse=True)
            return [self._view(state) for state in states]

    def delete(self, session_id: str | UUID) -> None:
        with self._lock:
            self._ensure_open()
            self._expire_idle_locked()
            state = self._find_locked(session_id)
            if state.operation is not None:
                raise SessionBusy("Session is still processing its previous request.")
            del self._sessions[state.id]
            _close_agent(state.agent)

    def _work(self, state: _Session, op: _Operation, prompt: str, model_id: str):
        if op.abandoned.is_set():
            return None
        if self._ensure_model is not None:
            self._ensure_model(model_id)
        if op.abandoned.is_set():
            return None
        if state.agent is None:
            state.agent = self._agent_factory()
        agent = op.agent = state.agent
        if callable(checkpoint := getattr(agent, "checkpoint_context", None)):
            op.checkpoint = checkpoint()
        if op.abandoned.is_set():
            return None
        return agent.ask(prompt, model_id=model_id)

    def _finish(self, state: _Session, op: _Operation, turn: SessionTurn | None = None) -> SessionView:
        with self._lock:
            if state.operation is not op:
                return self._view(state)
            if self._closed or op.abandoned.is_set():
                turn = None
            if turn is not None:
                state.turns.append(turn)
                state.model_id = turn.model_id
                state.updated_at = turn.created_at
            elif op.agent is not None and not self._closed:
                try:
                    if op.checkpoint is _UNAVAILABLE or not callable(
                        restore := getattr(op.agent, "restore_context", None)
                    ):
                        # A custom agent lacking the checkpoint API cannot be reused safely.
                        raise RuntimeError("Agent has no context checkpoint API.")
                    restore(op.checkpoint)
                except Exception:
                    _close_agent(state.agent)
                    state.agent = None
            state.operation = None
            state.idle_since = self._clock()
            self._in_flight -= 1
            if self._closed:
                self._sessions.pop(state.id, None)
                _close_agent(state.agent)
                state.agent = None
            return self._view(state)

    def _abandon(self, state: _Session, op: _Operation) -> None:
        op.abandoned.set()
        if op.future is not None:
            # A concurrent.futures callback also runs if the ASGI loop has closed.
            op.future.add_done_callback(lambda _: self._finish(state, op))

    async def chat(self, session_id: str | UUID, prompt: str, *, model_id: str | None = None) -> SessionChat:
        prompt = self._sanitize(prompt)
        with self._lock:
            self._ensure_open()
            self._expire_idle_locked()
            state = self._find_locked(session_id)
            if state.operation is not None:
                raise SessionBusy("Session is still processing its previous request.")
            if self._in_flight >= self._max_parallel:
                raise SessionCapacity("All Agent workers are busy; retry shortly.")
            selected = model_id if model_id is not None else state.model_id
            op = _Operation()
            state.operation = op
            self._in_flight += 1
            try:
                op.future = self._pool.submit(self._work, state, op, prompt, selected)
            except BaseException:
                self._finish(state, op)
                raise

        future = asyncio.wrap_future(op.future)
        future.add_done_callback(_observe_async_failure)
        try:
            done, _ = await asyncio.wait({future}, timeout=self._request_timeout)
            if not done:
                raise SessionTimedOut("Request deadline exceeded; the session is busy until its worker stops.")
            result = future.result()
            if result is None or op.abandoned.is_set():
                raise SessionStoreClosed("Session service is shutting down.")
            entry = None
            if result.status not in _FAILED_TURN_STATUSES:
                response = self._sanitize(result.text)
                if len(response) > _TRANSCRIPT_MAX_CHARS:
                    response = response[:_TRANSCRIPT_MAX_CHARS] + "…"
                entry = SessionTurn(prompt, response, result.model_id, result.status, self._utc_now())
        except (asyncio.CancelledError, SessionTimedOut):
            self._abandon(state, op)
            raise
        except BaseException:
            self._finish(state, op)
            raise
        return SessionChat(self._finish(state, op, entry), result)

    async def aclose(self) -> None:
        """Reject new work, release idle Agents, and give busy workers a bounded grace period."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            pending = []
            for state in list(self._sessions.values()):
                if state.operation is None:
                    self._sessions.pop(state.id, None)
                    _close_agent(state.agent)
                else:
                    op = state.operation
                    self._abandon(state, op)
                    pending.append(op.future)
            self._pool.shutdown(wait=False, cancel_futures=True)
        if pending and self._shutdown_grace > 0:
            futures = {asyncio.wrap_future(f) for f in pending if f is not None}
            for future in futures:
                future.add_done_callback(_observe_async_failure)
            if futures:
                await asyncio.wait(futures, timeout=self._shutdown_grace)
