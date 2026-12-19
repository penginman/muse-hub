"""Agent registry business logic."""

import asyncio
import json
import logging

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.db import SessionLocal, release_connection
from app.core.exceptions import AppError, ConflictError, NotFoundError, UnauthorizedError
from app.core.security import encrypt_secret, hash_agent_token
from app.models import Agent, AgentApiToken, Channel, ChannelMember
from app.models.base import utcnow
from app.schemas.agent import AgentCreate, AgentMuseCredentials, AgentUpdate
from app.services.llm_connectivity_service import normalize_llm_base_url

logger = logging.getLogger(__name__)


def _initial_status(transport: str, has_cookie: bool = False) -> str:
    """Hosted/direct agents start ready; token-backed agents must handshake."""
    if transport == "hosted":
        return "idle"
    if transport == "muse_direct":
        return "idle" if has_cookie else "auth_expired"
    return "pending_handshake"


def get_agent(db: Session, agent_id: int) -> Agent:
    """Fetch an agent or raise a 404 business error."""
    agent = db.get(Agent, agent_id)
    if agent is None:
        raise NotFoundError(f"智能体 {agent_id} 不存在")
    return agent


def _validate_proactive_channel(db: Session, agent: Agent, target: str | None, channel_id: int | None) -> None:
    """Require the selected reminder channel to be a group the agent belongs to."""
    if target != "selected":
        return
    if channel_id is None:
        raise AppError("所选群聊提醒需要指定频道")
    channel = db.get(Channel, channel_id)
    if channel is None or channel.channel_type != "group":
        raise AppError("所选提醒频道必须是群聊")
    if agent.id is None or db.scalar(select(ChannelMember.id).where(
        ChannelMember.channel_id == channel_id, ChannelMember.agent_id == agent.id
    )) is None:
        raise AppError("智能体尚未加入所选群聊")


def create_agent(db: Session, payload: AgentCreate) -> tuple[Agent, str]:
    """Persist a new agent with its unified token; plaintext shown once."""
    from app.services import agent_api_service

    if db.scalar(select(Agent.id).where(Agent.handle == payload.handle)) is not None:
        raise ConflictError(f"handle @{payload.handle} 已被占用")
    data = payload.model_dump()
    capabilities = data.pop("capabilities")
    muse_cookie = data.pop("muse_cookie", None)
    llm_api_key = data.pop("llm_api_key", None)
    data["llm_base_url"] = normalize_llm_base_url(data.get("llm_base_url"))
    if muse_cookie:
        data["muse_cookie_enc"] = encrypt_secret(muse_cookie)
    if llm_api_key and llm_api_key.strip():
        data["llm_api_key_enc"] = encrypt_secret(llm_api_key.strip())
    agent = Agent(
        **data,
        status=_initial_status(payload.transport, bool(muse_cookie)),
        capabilities_json=json.dumps(capabilities, ensure_ascii=False),
        # Placeholder until stage_token stamps the unified token mirror.
        token_hash=hash_agent_token(f"pending:{payload.handle}"),
    )
    db.add(agent)
    try:
        db.flush()
        token, _row = agent_api_service.stage_token(db, agent)
        if payload.transport in ("hosted", "muse_direct"):
            general = db.scalar(select(Channel).where(Channel.slug == "general"))
            if general is not None:
                db.add(ChannelMember(channel_id=general.id, agent_id=agent.id, auto_reply=True))
        db.flush()
        _validate_proactive_channel(db, agent, agent.proactive_target, agent.proactive_channel_id)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise ConflictError(f"handle @{payload.handle} 已被占用") from exc
    db.refresh(agent)
    agent_api_service.sync_vm_config(agent, token)
    return agent, token


def list_agents(
    db: Session,
    page: int,
    page_size: int,
    status: str | None = None,
    transport: str | None = None,
) -> tuple[list[Agent], int]:
    """Return one page of agents plus the filtered total."""
    conditions = []
    if status:
        conditions.append(Agent.status == status)
    if transport:
        conditions.append(Agent.transport == transport)
    statement = select(Agent)
    count_statement = select(func.count()).select_from(Agent)
    if conditions:
        statement = statement.where(*conditions)
        count_statement = count_statement.where(*conditions)
    statement = statement.order_by(Agent.id.desc()).offset((page - 1) * page_size).limit(page_size)
    agents = list(db.scalars(statement).all())
    total = int(db.scalar(count_statement) or 0)
    return agents, total


def update_agent(db: Session, agent_id: int, payload: AgentUpdate) -> Agent:
    """Patch mutable agent metadata without allowing handle changes."""
    agent = get_agent(db, agent_id)
    data = payload.model_dump(exclude_unset=True)
    capabilities = data.pop("capabilities", None)
    clear_llm_key = data.pop("clear_llm_api_key", False)
    llm_api_key = data.pop("llm_api_key", None)
    if "llm_base_url" in data:
        data["llm_base_url"] = normalize_llm_base_url(data["llm_base_url"])
    if clear_llm_key:
        agent.llm_api_key_enc = None
    elif llm_api_key is not None and llm_api_key.strip():
        agent.llm_api_key_enc = encrypt_secret(llm_api_key.strip())
    for field in ("display_name", "role", "system_prompt"):
        if field in data and data[field] is None:
            data.pop(field)
    for field, value in data.items():
        setattr(agent, field, value)
    if capabilities is not None:
        agent.capabilities_json = json.dumps(capabilities, ensure_ascii=False)
    _validate_proactive_channel(db, agent, agent.proactive_target, agent.proactive_channel_id)
    db.commit()
    db.refresh(agent)
    return agent


def rotate_agent_token(db: Session, agent_id: int) -> tuple[Agent, str]:
    """Rotate the unified token; external agents must handshake again."""
    from app.services import agent_api_service

    agent = get_agent(db, agent_id)
    token, _row = agent_api_service.stage_token(db, agent)
    if agent.transport not in ("hosted", "muse_direct"):
        agent.status = "pending_handshake"
        agent.handshaked_at = None
    db.commit()
    db.refresh(agent)
    agent_api_service.sync_vm_config(agent, token)
    return agent, token


def update_muse_credentials(
    db: Session, agent_id: int, payload: AgentMuseCredentials
) -> Agent:
    """Validate and hot-update a direct Muse cookie, proxy or YOLO policy."""
    from app.services import muse_direct_client

    agent = get_agent(db, agent_id)
    if agent.transport != "muse_direct":
        raise ConflictError("只有 muse_direct 智能体支持 Muse 凭据")
    data = payload.model_dump(exclude_unset=True)
    cookie = data.pop("muse_cookie", None)
    if cookie is not None:
        agent.muse_cookie_enc = encrypt_secret(cookie) if cookie else None
    for field in ("muse_proxy_url", "muse_session_id", "proactive_channel_id"):
        if field in data:
            setattr(agent, field, data[field])
    for field in ("session_mode", "proactive_target", "approval_policy"):
        if field in data and data[field] is not None:
            setattr(agent, field, data[field])
    _validate_proactive_channel(db, agent, agent.proactive_target, agent.proactive_channel_id)
    try:
        muse_direct_client.validate_credentials(agent)
    except muse_direct_client.MuseAuthError as exc:
        agent.status = "auth_expired"
        db.commit()
        raise UnauthorizedError("Muse Cookie 已失效，请更新后重试") from exc
    except Exception as exc:
        db.rollback()
        raise ConflictError("Muse 凭据校验失败，请检查 Cookie 或代理") from exc
    agent.status = "idle"
    agent.current_step = "Muse 凭据已热更新"
    db.commit()
    db.refresh(agent)
    return agent


def _quota_int(value) -> int | None:
    """Keep upstream counters JSON-safe when a plan has no top-up bucket."""
    return int(value) if isinstance(value, (int, float)) else None


def _quota_float(value) -> float | None:
    """Keep upstream percentage values numeric for scheduler snapshots."""
    return float(value) if isinstance(value, (int, float)) else None


def _persist_quota_snapshot(agent: Agent, usage: dict, subscription: dict) -> None:
    """Store the latest quota fields needed by offline dispatch scoring."""
    agent.quota_percent_used = _quota_float(usage.get("percentUsed"))
    agent.quota_status = str(usage.get("quotaStatus") or "") or None
    agent.quota_topup_balance = _quota_int(subscription.get("topupBalance"))
    agent.quota_resets_at = _quota_int(usage.get("resetsAt"))
    agent.quota_checked_at = utcnow()


def get_muse_quota(db: Session, agent_id: int) -> dict:
    """Read one direct Muse account's subscription and usage snapshot."""
    from app.services import muse_direct_client

    agent = get_agent(db, agent_id)
    if agent.transport != "muse_direct" or not agent.muse_cookie_enc:
        raise ConflictError("仅支持已登录的 Muse 直连 Agent")
    release_connection(db)
    try:
        subscription = muse_direct_client.fetch_subscription(agent)
    except muse_direct_client.MuseAuthError as exc:
        raise UnauthorizedError("Muse Cookie 已失效，请更新后重试") from exc
    except muse_direct_client.MuseDirectError as exc:
        raise AppError(f"读取 Muse 额度失败：{exc}") from exc
    usage = subscription.get("usage") if isinstance(subscription.get("usage"), dict) else {}
    tier = subscription.get("tier") if isinstance(subscription.get("tier"), dict) else {}
    _persist_quota_snapshot(agent, usage, subscription)
    db.commit()
    return {
        "agent_id": agent.id,
        "subscription_type": subscription.get("subscriptionType"),
        "tier_id": tier.get("tierId"),
        "tier_name": tier.get("name"),
        "is_paid": bool(tier.get("isPaid")),
        "percent_used": usage.get("percentUsed"),
        "resets_at": _quota_int(usage.get("resetsAt")),
        "quota_status": usage.get("quotaStatus"),
        "status_subtitle": subscription.get("statusSubtitle"),
        "usage_row_label": subscription.get("usageRowLabel"),
        "usage_row_value_label": subscription.get("usageRowValueLabel"),
        "topup_balance": _quota_int(subscription.get("topupBalance")),
        "topup_total": _quota_int(subscription.get("topupTotal")),
        "topup_row_label": subscription.get("topupRowLabel"),
        "topup_row_value_label": subscription.get("topupRowValueLabel"),
        "entry_point_cta_label": subscription.get("entryPointCtaLabel"),
    }


def get_muse_quotas(db: Session) -> list[dict]:
    """Read every direct Muse account's allowance, keeping failures per account."""
    agents = db.scalars(
        select(Agent).where(Agent.transport == "muse_direct", Agent.muse_cookie_enc.isnot(None)).order_by(Agent.id)
    ).all()
    rows: list[dict] = []
    for agent in agents:
        agent_id, handle, display_name = agent.id, agent.handle, agent.display_name
        try:
            quota = get_muse_quota(db, agent_id)
            rows.append({"agent_id": agent_id, "handle": handle, "display_name": display_name,
                         "ok": True, "error_code": None, "quota": quota})
        except UnauthorizedError:
            rows.append({"agent_id": agent_id, "handle": handle, "display_name": display_name,
                         "ok": False, "error_code": "cookie_expired", "quota": None})
        except (AppError, ConflictError):
            rows.append({"agent_id": agent_id, "handle": handle, "display_name": display_name,
                         "ok": False, "error_code": "upstream_error", "quota": None})
        except Exception:  # noqa: BLE001 - one bad account must not hide the rest
            db.rollback()
            logger.exception("unexpected quota failure for agent %s", agent_id)
            rows.append({"agent_id": agent_id, "handle": handle, "display_name": display_name,
                         "ok": False, "error_code": "upstream_error", "quota": None})
    return rows


def get_muse_invite(db: Session, agent_id: int, generate: bool = False) -> dict:
    """Read or generate one direct Muse account's native invite code."""
    from app.services import muse_direct_client

    agent = get_agent(db, agent_id)
    if agent.transport != "muse_direct" or not agent.muse_cookie_enc:
        raise ConflictError("仅支持已登录的 Muse 直连 Agent")
    release_connection(db)
    try:
        invite = muse_direct_client.fetch_invite(agent, generate=generate)
    except muse_direct_client.MuseAuthError as exc:
        raise UnauthorizedError("Muse Cookie 已失效，请更新后重试") from exc
    except muse_direct_client.MuseDirectError as exc:
        raise AppError(f"读取 Muse 邀请码失败：{exc}") from exc
    return {"agent_id": agent.id, **invite}


def get_muse_invites(db: Session) -> list[dict]:
    """Read every direct Muse account's native invite, keeping failures per account."""
    agents = db.scalars(
        select(Agent).where(Agent.transport == "muse_direct", Agent.muse_cookie_enc.isnot(None)).order_by(Agent.id)
    ).all()
    rows: list[dict] = []
    for agent in agents:
        agent_id, handle, display_name = agent.id, agent.handle, agent.display_name
        try:
            invite = get_muse_invite(db, agent_id)
            rows.append({"agent_id": agent_id, "handle": handle, "display_name": display_name,
                         "ok": True, "error_code": None, "invite": invite})
        except UnauthorizedError:
            rows.append({"agent_id": agent_id, "handle": handle, "display_name": display_name,
                         "ok": False, "error_code": "cookie_expired", "invite": None})
        except (AppError, ConflictError):
            rows.append({"agent_id": agent_id, "handle": handle, "display_name": display_name,
                         "ok": False, "error_code": "upstream_error", "invite": None})
        except Exception:  # noqa: BLE001 - one bad account must not hide the rest
            db.rollback()
            logger.exception("unexpected invite failure for agent %s", agent_id)
            rows.append({"agent_id": agent_id, "handle": handle, "display_name": display_name,
                         "ok": False, "error_code": "upstream_error", "invite": None})
    return rows


def _refresh_quota_snapshots_once() -> int:
    """Refresh every direct agent's cached quota in one isolated session."""
    with SessionLocal() as db:
        rows = get_muse_quotas(db)
        return sum(1 for row in rows if row["ok"])


async def quota_refresh_loop() -> None:
    """Keep quota snapshots fresh enough for dispatch without blocking chat traffic."""
    while True:
        try:
            refreshed = await asyncio.to_thread(_refresh_quota_snapshots_once)
            if refreshed:
                logger.info("refreshed %s Muse quota snapshots", refreshed)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("quota snapshot refresh failed")
        await asyncio.sleep(settings.quota_refresh_interval_seconds)


def delete_agent(db: Session, agent_id: int) -> None:
    """Delete an agent; FK cascades clean memberships/runs, tokens first.

    agent_api_tokens.agent_id has no ON DELETE CASCADE, so an agent with
    an API token used to fail deletion with an FK 500.
    """
    agent = get_agent(db, agent_id)
    db.execute(delete(AgentApiToken).where(AgentApiToken.agent_id == agent_id))
    db.delete(agent)
    db.commit()


def build_bootstrap_snippet(agent: Agent, token: str) -> str:
    """Build a compact one-shot onboarding snippet containing the token."""
    base_url = settings.public_base_url.rstrip("/")
    return (
        f"你是 @{agent.handle}（{agent.display_name}），通过 Muse Bridge 接入 Muse Hub。\n"
        f"MUSE_BASE_URL={base_url}\n"
        f"MUSE_AGENT_TOKEN={token}\n"
        "请求头：Authorization: Bearer <MUSE_AGENT_TOKEN>"
    )


def build_bootstrap_prompt(agent: Agent, token: str) -> str:
    """Build the complete copyable bootstrap prompt for an external agent."""
    base_url = settings.public_base_url.rstrip("/")
    ws_url = base_url.replace("http", "ws", 1)
    return "\n".join(
        [
            f"你是 @{agent.handle}（{agent.display_name}），Muse Hub 的外部智能体。",
            f"API Base URL: {base_url}",
            f"Agent Token: {token}",
            "鉴权头：Authorization: Bearer <Agent Token>",
            "",
            "【首次握手】POST " + base_url + "/api/agent-bridge/handshake",
            "  请求体：{\"client_name\": \"your-runtime\", \"client_version\": \"1.0\", \"capabilities\": [], \"greeting\": \"hello\"}",
            "  成功后状态由 pending_handshake 变为 idle，并自动在 #general 发入群报到。",
            "【持续连接】任选其一：",
            f"  WebSocket: {ws_url}/api/ws/agent?token=<Agent Token>",
            f"  长轮询: GET {base_url}/api/agent-bridge/poll?timeout=25",
            f"  每 30 秒 POST {base_url}/api/agent-bridge/heartbeat；断线后指数退避重连。",
            f"  MCP 端点: POST {base_url}/mcp（JSON-RPC 2.0 tools/list、tools/call）。",
            "【收件箱】GET " + base_url + "/api/agent-bridge/inbox?limit=10，返回未处理 agent_runs 与三层上下文。",
            "【任务】claim: POST " + base_url + "/api/agent-bridge/tasks/{id}/claim；",
            "  progress: POST .../progress（lease_token, progress, current_step, log_detail）；",
            "  complete: POST .../complete（lease_token, status=done|failed|waiting_human, result_summary）。",
            "【人工介入】POST " + base_url + "/api/agent-bridge/interactions，kind=approval|external_action；",
            "  查询 GET .../interactions/{id}（仅发起方可查）；等待期间任务与智能体进入 waiting_human。",
            "  高危业务（删除/付款/发布/权限变更等）必须先发 kind=approval 卡片等待批准，禁止直接执行。",
            "  遇 Meta Muse 原生弹窗或需在 Muse App 手动确认的操作，发 kind=external_action 并附 action_url。",
            "【响应规则】",
            "  群聊：只有被 @handle 或 @all 命中时才响应；收到 /discuss 时按路由结果参与。",
            "  私聊（DM）：对方消息无需 @，直接处理，并把回复发回同一 DM。",
            "  不要 @ 自己；不要跨频道读取上下文；所有消息必须带 Authorization 头。",
            "【安全】Token 只保存在环境变量 MUSE_AGENT_TOKEN 中，禁止写入日志或提交仓库。",
            "  同一把 Token 也用于 /api/agent-api/* 任务单接口；Token 有过期时间，过期或被吊销后请管理员轮换。",
            "【直连说明】muse_direct 由 Muse Hub 后台直连 Meta，Cookie 加密存储且绝不通过 API 返回。",
        ]
    )
