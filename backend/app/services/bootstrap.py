"""Startup bootstrap: default admin account and #general channel."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.security import hash_password
from app.models import Agent, AgentRun, Channel, User
from app.services import run_service


def ensure_default_admin(db: Session) -> None:
    """Create the configured admin account when it does not exist yet."""
    existing = db.scalar(select(User.id).where(User.username == settings.admin_username))
    if existing is not None:
        return
    db.add(
        User(
            username=settings.admin_username,
            password_hash=hash_password(settings.admin_password),
            role="admin",
        )
    )
    db.commit()


def ensure_general_channel(db: Session) -> None:
    """Create the default #general channel when it does not exist yet."""
    existing = db.scalar(select(Channel.id).where(Channel.slug == "general"))
    if existing is not None:
        return
    db.add(Channel(slug="general", name="#general", topic="默认频道"))
    db.commit()


def recover_orphaned_runs(db: Session) -> int:
    """Fail runs left running by a restart and release their busy agents."""
    runs = list(db.scalars(select(AgentRun).where(AgentRun.status == "running")).all())
    for run in runs:
        run_service.transition(
            db, run, "failed", expected="running",
            reason="server_restarted", actor="bootstrap")
    agents = list(db.scalars(select(Agent).where(Agent.status.in_(("working", "thinking")))).all())
    for agent in agents:
        agent.status = "idle"
        agent.current_task_id = None
        agent.current_step = "服务重启后已恢复"
    db.commit()
    return len(runs)


def bootstrap_defaults(db: Session) -> None:
    """Idempotently seed data required for a usable installation."""
    ensure_default_admin(db)
    ensure_general_channel(db)
