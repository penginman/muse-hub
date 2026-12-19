"""Scheduled job model for the v1.1 second-level scheduler."""

from sqlalchemy import Boolean, Column, DateTime, Integer, MetaData, String, Table, Text

from app.models.base import Base, utcnow

scheduled_jobs_metadata = MetaData()
scheduled_jobs_table = Table(
    "scheduled_jobs",
    scheduled_jobs_metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("channel_id", Integer, nullable=False, index=True),
    Column("target_agent_id", Integer, nullable=True, index=True),
    Column("destination_type", String(16), nullable=False, default="main"),
    Column("destination_channel_id", Integer, nullable=True, index=True),
    Column("title", String(120), nullable=False),
    Column("prompt", Text, nullable=False),
    Column("schedule_type", String(16), nullable=False, default="once"),
    Column("run_at", DateTime(timezone=True), nullable=True),
    Column("interval_seconds", Integer, nullable=True),
    Column("daily_time", String(8), nullable=True),
    Column("timezone", String(64), nullable=False, default="Asia/Shanghai"),
    Column("enabled", Boolean, nullable=False, default=True),
    Column("next_run_at", DateTime(timezone=True), nullable=True, index=True),
    Column("claimed_until", DateTime(timezone=True), nullable=True),
    Column("last_run_at", DateTime(timezone=True), nullable=True),
    Column("last_status", String(8), nullable=True),
    Column("last_error", Text, nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False, default=utcnow),
)


class ScheduledJob(Base):
    """A reminder or agent prompt that fires once, on an interval or daily."""

    __table__ = scheduled_jobs_table
