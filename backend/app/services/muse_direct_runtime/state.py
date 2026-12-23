"""Shared state for the direct Muse runtime."""

import asyncio
import logging


logger = logging.getLogger("muse.muse_direct_runner")

# Legacy in-memory cooldown state: kept for import compatibility, no longer used by renewal.
_refresh_cooldown: dict[int, float] = {}

_seen_task_runs: dict[int, set[str]] = {}

_session_seen_seq: dict[tuple[int, str], int] = {}

_agent_workers: dict[int, asyncio.Task] = {}

REFRESH_COOLDOWN_SECONDS = 1800.0

PROGRESS_STEP_LIMIT = 1000


__all__ = [
    "logger",
    "_refresh_cooldown",
    "_seen_task_runs",
    "_session_seen_seq",
    "_agent_workers",
    "REFRESH_COOLDOWN_SECONDS",
    "PROGRESS_STEP_LIMIT",
]
