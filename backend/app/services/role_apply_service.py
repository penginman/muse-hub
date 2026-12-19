"""Apply one role card to several direct Muse agents with rollback."""

import logging

from sqlalchemy.orm import Session

from app.core.exceptions import AppError
from app.services import muse_direct_client, workspace_service

logger = logging.getLogger(__name__)
_PERSONA_FILES = ("SOUL.md", "IDENTITY.md")


def _snapshot(agent) -> dict:
    return {
        "role": agent.role,
        "identity_vibe": agent.identity_vibe,
        "persona_synced_at": agent.persona_synced_at,
        "files": {name: muse_direct_client.read_workspace_file(agent, name) for name in _PERSONA_FILES},
    }


def _restore(agent, snapshot: dict) -> None:
    for name, content in snapshot["files"].items():
        muse_direct_client.write_workspace_file(agent, name, content)
    agent.role = snapshot["role"]
    agent.identity_vibe = snapshot["identity_vibe"]
    agent.persona_synced_at = snapshot["persona_synced_at"]


def _rollback(db: Session, agents: list, snapshots: dict) -> None:
    for agent in agents:
        try:
            _restore(agent, snapshots[agent.id])
        except Exception:  # noqa: BLE001 - keep restoring the remaining agents
            logger.exception("role apply rollback failed for agent %s", agent.id)
    db.commit()


def apply_role_to_agents(
    db: Session, agent_ids: list[int], *, label: str, role: str, prompt: str,
    tagline: str = "", vibe: str = "", backup_before_burn: bool = True,
) -> dict:
    """Apply a role to every chosen direct Muse agent, or restore all on failure."""
    ids = list(dict.fromkeys(agent_ids))
    if not ids:
        raise AppError("请选择至少一个直连 Muse")
    agents = [workspace_service.get_direct_agent(db, agent_id) for agent_id in ids]
    snapshots = {agent.id: _snapshot(agent) for agent in agents}
    try:
        for agent in agents:
            workspace_service.burn_persona_files(
                db, agent, label, role, prompt, tagline=tagline, vibe=vibe,
                # Fork keeps write_team_rules on burn-persona, but bulk role
                # apply only rewrites persona files so rollback stays exact.
                write_team_rules=False,
                backup_before_burn=backup_before_burn,
            )
    except Exception as exc:  # noqa: BLE001 - restore every target, including a partial write
        _rollback(db, agents, snapshots)
        raise AppError(f"批量应用失败，已回滚：{exc}") from exc
    return {"applied_agent_ids": [agent.id for agent in agents], "count": len(agents)}
