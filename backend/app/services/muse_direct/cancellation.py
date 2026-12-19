"""Cooperative per-run cancellation state for direct Meta Muse runs.

Tokens are registered by run_id at claim time, so a stop signal lands
exactly on the run it was confirmed for: preparation-period stops are
seen before the prompt is sent, and a successor run of the same agent
is never signalled by its predecessor's cancellation.
"""

import threading

from app.services.muse_direct.state import _CANCEL_EVENTS, _CANCEL_LOCK

# run_id -> (agent_id, event); _CANCEL_EVENTS keeps the legacy
# agent_id -> event view for callers that only know the agent.
_RUN_EVENTS: dict[int, tuple[int | None, threading.Event]] = {}


def register_cancel_event(run_id: int, agent_id: int | None) -> threading.Event:
    """Register (or fetch) the cancel token for one claimed run."""
    with _CANCEL_LOCK:
        existing = _RUN_EVENTS.get(run_id)
        if existing is not None:
            return existing[1]
        evt = threading.Event()
        _RUN_EVENTS[run_id] = (agent_id, evt)
        if agent_id is not None:
            _CANCEL_EVENTS[agent_id] = evt
        return evt


def clear_cancel_event(run_id: int, evt: threading.Event | None = None) -> None:
    """Drop one run's token; a successor's token is left untouched."""
    with _CANCEL_LOCK:
        current = _RUN_EVENTS.get(run_id)
        if current is None or (evt is not None and current[1] is not evt):
            return
        agent_id, event = _RUN_EVENTS.pop(run_id)
        if agent_id is not None and _CANCEL_EVENTS.get(agent_id) is event:
            _CANCEL_EVENTS.pop(agent_id, None)


def interrupt_run(run_id: int) -> bool:
    """Signal exactly this run's waiter; False when it never registered."""
    with _CANCEL_LOCK:
        current = _RUN_EVENTS.get(run_id)
        if current is None:
            return False
        current[1].set()
        return True


def interrupt_agent(agent_id: int) -> None:
    """Legacy: signal every registered run of this agent."""
    with _CANCEL_LOCK:
        for owner, evt in _RUN_EVENTS.values():
            if owner == agent_id:
                evt.set()
        evt = _CANCEL_EVENTS.get(agent_id)
        if evt is not None:
            evt.set()


def _begin_cancel_event(agent_id: int | None) -> threading.Event | None:
    """Legacy agent-scoped token for sends without a run (openai-compat)."""
    if agent_id is None:
        return None
    evt = threading.Event()
    with _CANCEL_LOCK:
        _CANCEL_EVENTS[agent_id] = evt
    return evt


def _clear_cancel_event(agent_id: int | None, evt: threading.Event | None) -> None:
    if agent_id is None or evt is None:
        return
    with _CANCEL_LOCK:
        if _CANCEL_EVENTS.get(agent_id) is evt:
            _CANCEL_EVENTS.pop(agent_id, None)


def _active_cancel_event(agent_id: int | None) -> threading.Event | None:
    if agent_id is None:
        return None
    with _CANCEL_LOCK:
        return _CANCEL_EVENTS.get(agent_id)


__all__ = [
    "register_cancel_event",
    "clear_cancel_event",
    "interrupt_run",
    "interrupt_agent",
    "_begin_cancel_event",
    "_clear_cancel_event",
    "_active_cancel_event",
]
