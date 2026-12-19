"""Workspace persona files and VM file access for direct Muse agents."""

import logging
import re
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import AppError, ConflictError, NotFoundError
from app.models import Agent
from app.models.base import utcnow
from app.services import muse_direct_client
from app.services.muse_direct import memory_git

logger = logging.getLogger(__name__)


def get_direct_agent(db: Session, agent_id: int) -> Agent:
    """Load one agent and require a logged-in direct Muse transport."""
    agent = db.get(Agent, agent_id)
    if agent is None:
        raise NotFoundError("Agent 不存在")
    if agent.transport != "muse_direct" or not agent.muse_cookie_enc:
        raise ConflictError("仅支持已登录的 Muse 直连 Agent")
    return agent


def _persona_summary(files: dict[str, str]) -> str:
    """Build a compact system prompt from SOUL.md and IDENTITY.md."""
    parts = [f"## {name}\n{content.strip()}" for name, content in files.items() if content.strip()]
    return "\n\n".join(parts)[:4000]


def read_workspace(agent: Agent) -> dict[str, str]:
    """Read all five whitelisted persona files concurrently."""
    names = muse_direct_client.WORKSPACE_PERSONA_FILES

    def read_one(name: str) -> tuple[str, str]:
        return name, muse_direct_client.read_workspace_file(agent, name)

    with ThreadPoolExecutor(max_workers=len(names)) as pool:
        return dict(pool.map(read_one, names))


def _reindex_after_write(agent: Agent) -> None:
    """Refresh the semantic memory index after a persona write, best effort."""
    try:
        memory_git.reindex_memory(agent)
    except Exception as exc:  # noqa: BLE001 - memory refresh must never block writes
        logger.warning("memory reindex failed for agent %s: %s", agent.id, exc)


def write_workspace(db: Session, agent: Agent, files: dict[str, str]) -> list[str]:
    """Write validated persona files and refresh the agent system prompt."""
    if not files:
        raise AppError("files 不能为空")
    unknown = [name for name in files if name not in muse_direct_client.WORKSPACE_PERSONA_FILES]
    if unknown:
        raise AppError(f"不允许访问工作区文件：{unknown[0]}")
    for name, content in files.items():
        muse_direct_client.write_workspace_file(agent, name, content)
    persona_keys = {"SOUL.md", "IDENTITY.md"} & set(files)
    if persona_keys:
        merged = {name: files[name] for name in sorted(persona_keys)}
        agent.system_prompt = _persona_summary(merged)
        agent.persona_synced_at = utcnow()
    db.commit()
    _reindex_after_write(agent)
    return list(files)


def _backup_vm_file(agent: Agent, filename: str, existing: str) -> str | None:
    """Save a timestamped backup of an existing VM file into your_files/backups."""
    if not (existing or "").strip():
        return None
    stamp = utcnow().strftime("%Y%m%d-%H%M%S")
    stem = filename.replace("/", "_")
    backup_name = f"{stem}.{stamp}.bak.md"
    try:
        res = muse_direct_client.upload_workspace_bytes(
            agent, backup_name, existing.encode("utf-8"), subdir="your_files/backups"
        )
        return str(res.get("path") or f"workspace/your_files/backups/{backup_name}")
    except Exception:  # noqa: BLE001 - best-effort backup never blocks write
        return None


def _yaml_scalar(value: str) -> str:
    """Quote one YAML scalar so colons, hashes and quotes survive parsing."""
    clean = " ".join(str(value or "").split())
    return '"' + clean.replace("\\", "\\\\").replace('"', '\\"') + '"'


_DEFAULT_IDENTITY_VIBE = "Warm and friendly"

_ROLE_VIBES = {
    "butler": "Warm, attentive and discreet",
    "assistant": "Helpful, precise and calm",
    "researcher": "Curious, methodical and exact",
    "engineer": "Direct, pragmatic and rigorous",
    "writer": "Expressive, thoughtful and clear",
    "designer": "Imaginative, detail-driven and playful",
    "analyst": "Objective, data-driven and concise",
    "teacher": "Patient, encouraging and structured",
    "ops": "Steady, vigilant and reliable",
    "reviewer": "Skeptical, thorough and fair",
    "member": _DEFAULT_IDENTITY_VIBE,
    "worker": _DEFAULT_IDENTITY_VIBE,
}


def resolve_identity_vibe(role: str, explicit: str = "") -> str:
    """Prefer an explicit vibe, otherwise map the role to a stable descriptor."""
    chosen = (explicit or "").strip()
    if chosen:
        return chosen[:120]
    return _ROLE_VIBES.get((role or "").strip().lower(), _DEFAULT_IDENTITY_VIBE)


def _compose_identity(
    agent: Agent, label: str, role: str, prompt: str, tagline: str, vibe: str = ""
) -> str:
    """Render IDENTITY.md with the YAML frontmatter Meta Muse parses into a display name."""
    name = (agent.display_name or label or agent.handle).strip()
    summary = re.split(r"[\n。！？!?]", (prompt or "").strip())[0].strip()
    description = summary[:160] or f"{label}（{role}）"
    front = [
        "---",
        f"name: {_yaml_scalar(name)}",
        f"creature: {_yaml_scalar(role)}",
        f"vibe: {_yaml_scalar(resolve_identity_vibe(role, vibe))}",
        f"tagline: {_yaml_scalar(tagline or f'{label} · {role}')}",
        f"description: {_yaml_scalar(description)}",
        "---",
    ]
    body = ["", f"# {name}", "", f"- Handle: @{agent.handle}", f"- 角色定位: {label} ({role})"]
    return "\n".join(front + body) + "\n"


def burn_persona_files(
    db: Session, agent: Agent, label: str, role: str, prompt: str,
    tagline: str = "", vibe: str = "", write_team_rules: bool = True,
    backup_before_burn: bool = True,
) -> dict:
    """Burn SOUL.md, IDENTITY.md and AGENTS.md into the Muse VM with optional pre-backup."""
    from app.services import rules_service

    clean_role = (role or agent.role or "worker").strip()
    clean_label = (label or agent.display_name or agent.handle).strip()
    clean_prompt = (prompt or agent.system_prompt or "").strip()
    soul_parts = [p for p in (f"# {clean_label} ({clean_role})", tagline.strip(), clean_prompt) if p]
    final_vibe = resolve_identity_vibe(clean_role, vibe)
    identity = _compose_identity(
        agent, clean_label, clean_role, clean_prompt, tagline.strip(), final_vibe
    )
    to_write = {"SOUL.md": "\n\n".join(soul_parts) + "\n", "IDENTITY.md": identity}
    if write_team_rules:
        layers = rules_service.prompt_layers(db, None)
        composed = rules_service.compose_rules(layers, selected=("system", "global"))
        to_write["AGENTS.md"] = f"# Muse Hub 协作规范\n\n{composed}\n"
    backups: list[str] = []
    if backup_before_burn:
        for fname in to_write:
            try:
                old = muse_direct_client.read_workspace_file(agent, fname)
            except Exception:  # noqa: BLE001
                old = ""
            saved = _backup_vm_file(agent, fname, old)
            if saved:
                backups.append(saved)
    with ThreadPoolExecutor(max_workers=len(to_write)) as pool:
        for fut in [pool.submit(muse_direct_client.write_workspace_file, agent, n, c) for n, c in to_write.items()]:
            fut.result()
    agent.role = clean_role
    agent.identity_vibe = final_vibe
    agent.persona_synced_at = utcnow()
    db.commit()
    _reindex_after_write(agent)
    # hubctl is no longer installed or referenced (shared workspace phase 1);
    # the field stays for API compatibility until the code is deleted.
    hubctl_installed = False
    return {
        "agent_id": agent.id, "written_files": list(to_write),
        "backups": backups, "persona_synced_at": agent.persona_synced_at,
        "hubctl_installed": hubctl_installed,
    }


_MEM_START = "<!-- muse-hub-memory:start -->"
_MEM_END = "<!-- muse-hub-memory:end -->"


def _merge_hub_memory_block(existing: str, section_body: str) -> str:
    """Replace or append the marked Muse Hub block without touching private VM notes."""
    block = f"{_MEM_START}\n{section_body.strip()}\n{_MEM_END}"
    base = existing or ""
    if _MEM_START in base and _MEM_END in base:
        head = base.split(_MEM_START, 1)[0].rstrip()
        tail = base.split(_MEM_END, 1)[1].lstrip()
        parts = [p for p in (head, block, tail) if p]
        return "\n\n".join(parts) + "\n"
    return (base.rstrip() + "\n\n" + block + "\n") if base.strip() else (block + "\n")


def _burn_memory_one(agent: Agent, target_file: str, section_body: str, backup: bool) -> tuple[int, str | None]:
    """Read, optionally backup, safely merge, and write one agent's MEMORY.md/USER.md."""
    existing = muse_direct_client.read_workspace_file(agent, target_file)
    backup_path = _backup_vm_file(agent, target_file, existing) if backup else None
    merged = _merge_hub_memory_block(existing, section_body)[:muse_direct_client.MAX_WORKSPACE_FILE_CHARS]
    muse_direct_client.write_workspace_file(agent, target_file, merged)
    return agent.id, backup_path


def burn_channel_memory_to_vms(
    db: Session, channel_id: int, item_ids: list[int], include_summary: bool,
    agent_ids: list[int], target_file: str = "MEMORY.md", backup_before_burn: bool = True,
) -> dict:
    """Append selected channel memories/summary into chosen direct Muse VMs safely."""
    from app.models import ContextItem
    from app.services import channel_service, context_service

    channel = channel_service.get_channel(db, channel_id)
    lines: list[str] = [f"## Muse Hub 共识记忆（来自 {channel.name}）"]
    selected_count = 0
    if item_ids:
        rows = list(db.scalars(select(ContextItem).where(
            ContextItem.channel_id == channel.id, ContextItem.id.in_(item_ids)
        ).order_by(ContextItem.id.asc())).all())
        for row in rows:
            tag = "决策" if row.kind == "decision" else "事实" if row.kind == "fact" else "摘要"
            lines.append(f"- [{tag}] {row.content.strip()}")
            selected_count += 1
    if include_summary:
        summary = context_service._active_summary(db, channel.id, None)
        if summary is not None and summary.content.strip():
            lines.append(summary.content.strip())
            selected_count += 1
    if selected_count == 0:
        raise AppError("请至少勾选一条记忆或历史摘要后再烧录")
    query = select(Agent).where(Agent.transport == "muse_direct", Agent.muse_cookie_enc.is_not(None))
    if agent_ids:
        query = query.where(Agent.id.in_(agent_ids))
    agents = list(db.scalars(query.order_by(Agent.id.asc())).all())
    if not agents:
        raise AppError("没有可用的已登录直连 Muse 成员")
    body = "\n".join(lines)
    burned, failed, backups = [], [], []
    with ThreadPoolExecutor(max_workers=min(5, len(agents))) as pool:
        futs = [pool.submit(_burn_memory_one, a, target_file, body, backup_before_burn) for a in agents]
        for a, fut in zip(agents, futs):
            try:
                aid, bpath = fut.result()
                burned.append(aid)
                if bpath:
                    backups.append({"agent_id": aid, "path": bpath})
            except Exception:  # noqa: BLE001
                failed.append(a.id)
    return {
        "target_file": target_file, "item_count": selected_count,
        "burned_agent_ids": burned, "failed": failed, "backups": backups,
    }


def _sync_one(agent: Agent, target_file: str, content: str, backup: bool) -> tuple[int, str | None]:
    backup_path = None
    if backup:
        try:
            old = muse_direct_client.read_workspace_file(agent, target_file)
        except Exception:  # noqa: BLE001 - best-effort pre-backup never blocks sync
            old = ""
        backup_path = _backup_vm_file(agent, target_file, old)
    muse_direct_client.write_workspace_file(agent, target_file, content)
    return agent.id, backup_path


def sync_user_profile(
    db: Session, content: str, target_file: str = "USER.md",
    backup_before_burn: bool = True, agent_ids: list[int] | None = None,
) -> dict:
    """Broadcast USER.md or AGENTS.md to selected or all logged-in direct Muse agents."""
    if target_file not in ("USER.md", "AGENTS.md"):
        raise AppError("全军团同步仅支持 USER.md 或 AGENTS.md")
    if len(content) > muse_direct_client.MAX_WORKSPACE_FILE_CHARS:
        raise AppError("文件内容不能超过 50000 字符")
    query = select(Agent).where(Agent.transport == "muse_direct", Agent.muse_cookie_enc.is_not(None))
    if agent_ids:
        query = query.where(Agent.id.in_(agent_ids))
    agents = list(db.scalars(query.order_by(Agent.id.asc())).all())
    if not agents:
        return {"target_file": target_file, "synced_agent_ids": [], "failed": [], "backups": []}
    synced: list[int] = []
    failed: list[int] = []
    backups: list[dict] = []
    with ThreadPoolExecutor(max_workers=min(5, len(agents))) as pool:
        futures = [pool.submit(_sync_one, a, target_file, content, backup_before_burn) for a in agents]
        for agent, future in zip(agents, futures):
            try:
                aid, bpath = future.result()
                synced.append(aid)
                if bpath:
                    backups.append({"agent_id": aid, "path": bpath})
            except Exception:  # noqa: BLE001 - report per-agent failures
                failed.append(agent.id)
    return {"target_file": target_file, "synced_agent_ids": synced, "failed": failed, "backups": backups}


def list_vm_files(db: Session, agent_id: int, subdir: str) -> dict:
    """List a validated VM directory for one direct agent."""
    agent = get_direct_agent(db, agent_id)
    try:
        base = muse_direct_client._normalize_vm_subdir(subdir)
        files = muse_direct_client.list_workspace_files(agent, base)
    except muse_direct_client.MuseDirectError as exc:
        raise AppError(str(exc)) from exc
    return {"agent_id": agent.id, "subdir": base, "files": files}


def download_vm_file(db: Session, agent_id: int, path: str) -> tuple[bytes, str]:
    """Download one validated VM file and return bytes plus basename."""
    agent = get_direct_agent(db, agent_id)
    try:
        ref = muse_direct_client._normalize_vm_path(path)
        data = muse_direct_client.download_workspace_file(agent, ref)
    except muse_direct_client.MuseDirectError as exc:
        raise AppError(str(exc)) from exc
    return data, ref.rsplit("/", 1)[-1]


def upload_vm_file(db: Session, agent_id: int, filename: str, data: bytes, subdir: str = "your_files") -> dict:
    """Upload one artifact to a validated VM directory for a direct agent."""
    agent = get_direct_agent(db, agent_id)
    try:
        result = muse_direct_client.upload_workspace_bytes(agent, filename, data, subdir)
    except muse_direct_client.MuseDirectError as exc:
        raise AppError(str(exc)) from exc
    return {"agent_id": agent.id, **result}


def delete_vm_file(db: Session, agent_id: int, path: str) -> dict:
    """Delete one ordinary VM artifact for a direct agent."""
    agent = get_direct_agent(db, agent_id)
    try:
        result = muse_direct_client.delete_workspace_file(agent, path)
    except muse_direct_client.MuseDirectError as exc:
        raise AppError(str(exc)) from exc
    return {"agent_id": agent.id, "deleted": True, "result": result}
