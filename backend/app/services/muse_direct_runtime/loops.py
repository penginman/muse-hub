"""Concurrent worker and scheduler loops for direct Muse runtime."""

import asyncio

from app.core.config import settings
from app.core.db import SessionLocal
from app.services import muse_direct_client
from app.services.muse_direct_runtime.approvals import sync_approvals_once
from app.services.muse_direct_runtime.helpers import _direct_agents, _next_queued_run
from app.services.muse_direct_runtime.proactive import sync_proactive_pushes_once
from app.services.muse_direct_runtime.runs import process_run
from app.services.muse_direct_runtime.state import _agent_workers, logger


def interrupt_agent(agent_id: int) -> None:
    """Interrupt an agent's in-flight _await_rich wait so new queued runs are never blocked."""
    muse_direct_client.interrupt_agent(agent_id)

def interrupt_run(run_id: int) -> bool:
    """Signal exactly one run's cancel token (per-run cancellation)."""
    return muse_direct_client.interrupt_run(run_id)

async def _drain_agent(agent_id: int, limit: int) -> int:
    """Drain queued runs for one agent sequentially while other agents run in parallel."""
    done = 0
    for _ in range(limit):
        with SessionLocal() as db:
            run = _next_queued_run(db, agent_id)
        if run is None:
            break
        await process_run(run.id, agent_id)
        done += 1
    return done

async def run_once(limit_per_agent: int = 3) -> int:
    """Drain queued runs concurrently across all authenticated direct agents."""
    with SessionLocal() as db:
        agent_ids = [agent.id for agent in _direct_agents(db)]
    if not agent_ids:
        return 0
    counts = await asyncio.gather(*(_drain_agent(aid, limit_per_agent) for aid in agent_ids))
    return sum(counts)

def _dispatch_agent_workers(limit_per_agent: int = 3) -> int:
    """Launch independent per-agent drain tasks so a slow browser run never blocks peers."""
    with SessionLocal() as db:
        agent_ids = [agent.id for agent in _direct_agents(db)]
        queued_ids = [aid for aid in agent_ids if _next_queued_run(db, aid) is not None]
    started = 0
    for aid in queued_ids:
        existing = _agent_workers.get(aid)
        if existing is not None and not existing.done():
            continue
        task = asyncio.create_task(_drain_agent(aid, limit_per_agent))
        _agent_workers[aid] = task
        task.add_done_callback(lambda _t, k=aid: _agent_workers.pop(k, None))
        started += 1
    return started

async def _queue_loop(interval_seconds: float) -> None:
    """Spawn non-blocking per-agent workers on a steady polling cadence."""
    while True:
        try:
            _dispatch_agent_workers()
        except asyncio.CancelledError:
            for worker in list(_agent_workers.values()):
                worker.cancel()
            raise
        except Exception as error:  # noqa: BLE001
            logger.exception("muse_direct queue loop error: %s", error)
        await asyncio.sleep(interval_seconds)

async def _approval_loop() -> None:
    """Sync Meta Sentinel approvals concurrently so pending replies never deadlock."""
    while True:
        try:
            await sync_approvals_once()
            await sync_proactive_pushes_once()
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001
            logger.exception("muse_direct approval loop error: %s", error)
        await asyncio.sleep(settings.muse_direct_approval_interval_seconds)

async def muse_direct_runner_loop(interval_seconds: float = 2.0) -> None:
    """Run the direct queue worker and Sentinel approval poller concurrently."""
    await asyncio.gather(_queue_loop(interval_seconds), _approval_loop())


__all__ = [
    "interrupt_agent",
    "interrupt_run",
    "_drain_agent",
    "run_once",
    "_dispatch_agent_workers",
    "_queue_loop",
    "_approval_loop",
    "muse_direct_runner_loop",
]
