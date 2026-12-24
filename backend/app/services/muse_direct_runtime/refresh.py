"""Persisted cookie-refresh backoff and dedicated renewal loop for direct Muse agents."""

import asyncio
import json
import time

from sqlalchemy import select

from app.core.config import settings
from app.core.db import SessionLocal
from app.models import Agent
from app.services import cloud_login_cdp
from app.services.muse_direct_runtime.state import logger

DEFAULT_BACKOFF_SCHEDULE = (120.0, 300.0, 900.0, 1800.0)
_STARTUP_DELAY_SECONDS = 5.0

_TRANSIENT_STEP_LABELS = {
    "rate_limited": "Meta 限流（429），保留登录态稍后重试",
    "challenge": "Meta 网关验证挑战，保留登录态稍后重试",
    "upstream_error": "Meta 上游暂不可用，保留登录态稍后重试",
}
_FALLBACK_TRANSIENT_STEP_LABEL = "Meta 暂态异常，保留登录态稍后重试"
TRANSIENT_STEP_LABELS = frozenset({
    *_TRANSIENT_STEP_LABELS.values(),
    _FALLBACK_TRANSIENT_STEP_LABEL,
})
IDLE_SYNC_STEP_LABEL = "云端同步登录态"


def _backoff_schedule() -> tuple[float, ...]:
    raw = str(getattr(settings, "muse_cookie_refresh_backoff_seconds", "") or "").strip()
    if not raw:
        return DEFAULT_BACKOFF_SCHEDULE
    values: list[float] = []
    for part in raw.split(","):
        try:
            sec = float(part.strip())
        except ValueError:
            continue
        if sec > 0:
            values.append(min(86400.0, max(30.0, sec)))
    return tuple(values) if values else DEFAULT_BACKOFF_SCHEDULE


def _load_state(agent: Agent) -> dict:
    try:
        data = json.loads(getattr(agent, "cookie_refresh_json", None) or "{}")
        return dict(data) if isinstance(data, dict) else {}
    except (TypeError, ValueError):
        return {}


def _dump_state(state: dict) -> str:
    return json.dumps(state, ensure_ascii=False, separators=(",", ":"))[:2000]


def compute_backoff_delay(fail_count: int, schedule: tuple[float, ...] | None = None) -> float:
    seq = schedule or _backoff_schedule()
    idx = min(max(1, int(fail_count)) - 1, len(seq) - 1)
    return float(seq[idx])


def reset_refresh_state(db, agent: Agent, *, now: float, source: str) -> None:
    prev = _load_state(agent)
    agent.cookie_refresh_json = _dump_state({
        "fail_count": 0,
        "next_attempt_at": 0.0,
        "last_attempt_at": prev.get("last_attempt_at") or now,
        "last_success_at": now,
        "last_error": None,
        "last_error_kind": None,
        "source": source,
    })


async def attempt_cookie_refresh(
    agent_id: int, *, source: str = "scheduler", force: bool = False, now: float | None = None
) -> bool:
    """Try one backoff-aware headless refresh on the MAIN event loop."""
    if source != "manual" and not settings.muse_cookie_auto_refresh_enabled:
        return False

    ts = time.time() if now is None else now
    with SessionLocal() as db:
        agent = db.get(Agent, agent_id)
        if agent is None or agent.transport != "muse_direct" or not agent.muse_cookie_enc:
            return False
        if agent.status != "auth_expired" and not force and source != "manual":
            return False
        state = _load_state(agent)
        next_at = float(state.get("next_attempt_at") or 0.0)
        if not force and source == "scheduler" and next_at and ts < next_at:
            return False

    ok, reason = await cloud_login_cdp.try_headless_refresh(
        agent_id,
        timeout=float(settings.muse_cookie_refresh_headless_timeout_seconds),
        wait_lock=False,
    )
    done_at = ts

    if reason in ("busy", "interactive_session_active"):
        logger.info("cookie refresh skipped agent_id=%s reason=%s source=%s", agent_id, reason, source)
        return False

    with SessionLocal() as db:
        agent = db.get(Agent, agent_id)
        if agent is None:
            return False
        state = _load_state(agent)
        state["last_attempt_at"] = done_at
        state["source"] = source

        if ok:
            reset_refresh_state(db, agent, now=done_at, source=source)
            if agent.status == "auth_expired":
                agent.status = "idle"
            db.commit()
            logger.info("cookie refresh succeeded agent_id=%s source=%s", agent_id, source)
            return True

        if reason in ("no_binary", "no_profile"):
            delay = float(_backoff_schedule()[-1])
            state["fail_count"] = int(state.get("fail_count") or 0)
            state["last_error_kind"] = reason
            state["last_error"] = "未安装 Chromium 或无云端 profile，30 分钟后复查"[:200]
            if agent.status == "auth_expired":
                agent.current_step = "自动续期缺少本地 profile/浏览器，请云端重登（将定期复查）"[:200]
        else:
            fail_count = int(state.get("fail_count") or 0) + 1
            delay = compute_backoff_delay(fail_count)
            state["fail_count"] = fail_count
            state["last_error_kind"] = "headless_failed"
            state["last_error"] = "headless 续期未拿到有效 Cookie（profile 可能已失效或上游暂态拒绝）"[:200]
            if agent.status == "auth_expired":
                agent.current_step = f"自动续期失败（第{fail_count}次），{int(delay)}秒后重试"[:200]
        state["next_attempt_at"] = done_at + delay
        agent.cookie_refresh_json = _dump_state(state)
        db.commit()
        logger.info(
            "cookie refresh failed agent_id=%s reason=%s fail_count=%s next_in=%.0fs source=%s",
            agent_id, reason, state.get("fail_count", 0), delay, source,
        )
        return False


async def sync_cookie_refreshes_once() -> int:
    """One non-blocking pass over auth_expired direct agents that are due."""
    if not settings.muse_cookie_auto_refresh_enabled:
        return 0
    with SessionLocal() as db:
        rows = db.execute(
            select(Agent.id, Agent.cookie_refresh_json)
            .where(
                Agent.transport == "muse_direct",
                Agent.muse_cookie_enc.is_not(None),
                Agent.status == "auth_expired",
            )
            .order_by(Agent.id.asc())
        ).all()
    now = time.time()
    due_ids: list[int] = []
    for agent_id, raw in rows:
        try:
            data = json.loads(raw or "{}")
            next_at = float(data.get("next_attempt_at") or 0.0) if isinstance(data, dict) else 0.0
        except (TypeError, ValueError):
            next_at = 0.0
        if next_at <= now:
            due_ids.append(agent_id)
    attempted = 0
    for agent_id in due_ids:
        await attempt_cookie_refresh(agent_id, source="scheduler", now=None)
        attempted += 1
    return attempted


async def cookie_refresh_loop() -> None:
    """Dedicated periodic cookie renewal loop (runs on main event loop)."""
    interval = float(settings.muse_cookie_refresh_scan_interval_seconds)
    await asyncio.sleep(min(interval, _STARTUP_DELAY_SECONDS))
    while True:
        try:
            await sync_cookie_refreshes_once()
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001
            logger.warning("muse_direct cookie refresh loop error: %s", type(error).__name__)
        await asyncio.sleep(float(settings.muse_cookie_refresh_scan_interval_seconds))


def _clear_stale_transient_step(agent: Agent) -> bool:
    """Restore the normal idle label only when a transient notice still lingers."""
    if agent.status != "idle":
        return False
    if (agent.current_step or "") not in TRANSIENT_STEP_LABELS:
        return False
    agent.current_step = IDLE_SYNC_STEP_LABEL
    return True


def _note_transient_auth_error(db, agent: Agent, error: BaseException, *, kind: str | None = None) -> None:
    """Record transient upstream/rate-limit/challenge signal without touching login status.

    Idle agents keep their current step: background polls fail routinely and
    must not dirty a healthy account's UI status.  Only auth_expired accounts
    surface the transient notice while renewal is pending.
    """
    from app.services.muse_direct.transport import classify_muse_error

    resolved_kind = kind or classify_muse_error(error)
    if agent.status == "auth_expired":
        label = _TRANSIENT_STEP_LABELS.get(resolved_kind, _FALLBACK_TRANSIENT_STEP_LABEL)
        agent.current_step = label[:200]
    try:
        db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()
    logger.info(
        "muse_direct non-auth transport signal agent_id=%s kind=%s status=%s",
        agent.id, resolved_kind, agent.status,
    )
