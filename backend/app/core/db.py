"""SQLite engine, session factory and schema initialisation."""

import re
from collections.abc import Generator
from pathlib import Path

from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings
from app.models.base import Base


def _database_url(db_path: str) -> str:
    """Resolve a filesystem path into a SQLite URL and ensure its directory."""
    if db_path == ":memory:":
        return "sqlite:///:memory:"
    path = Path(db_path).expanduser()
    if not path.is_absolute():
        path = Path(__file__).resolve().parents[2] / path
    path.parent.mkdir(parents=True, exist_ok=True)
    return f"sqlite:///{path.as_posix()}"


DATABASE_URL = _database_url(settings.db_path)

def _engine_kwargs(database_url: str) -> dict:
    """Use an explicit QueuePool for file SQLite; in-memory DBs keep their pool."""
    kwargs = {"connect_args": {"check_same_thread": False}, "pool_pre_ping": True}
    if database_url != "sqlite:///:memory:":
        kwargs.update(
            pool_size=settings.db_pool_size,
            max_overflow=settings.db_max_overflow,
            pool_timeout=settings.db_pool_timeout_seconds,
        )
    return kwargs


engine = create_engine(DATABASE_URL, **_engine_kwargs(DATABASE_URL))


@event.listens_for(engine, "connect")
def _apply_sqlite_pragmas(dbapi_connection, _connection_record) -> None:
    """Enable WAL, foreign keys, a short busy timeout and normal sync."""
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.execute("PRAGMA busy_timeout=5000")
    cursor.execute("PRAGMA synchronous=NORMAL")
    cursor.close()


SessionLocal = sessionmaker(
    bind=engine,
    autoflush=False,
    autocommit=False,
    expire_on_commit=False,
)


def release_connection(db: Session) -> None:
    """End the current transaction so its pooled connection returns immediately.

    Call before long network waits (agent replies, upstream polls, downloads).
    Loaded objects stay usable because sessions use ``expire_on_commit=False``;
    the next query transparently checks out a fresh connection.
    """
    db.commit()


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency yielding a scoped SQLAlchemy session."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _table_columns(connection, table: str) -> set[str]:
    """Return existing column names for one SQLite table."""
    rows = connection.execute(text(f"PRAGMA table_info({table})")).fetchall()
    return {str(row[1]) for row in rows}


def _ensure_column(connection, table: str, column: str, ddl: str) -> None:
    """Add a missing column with an idempotent, non-destructive ALTER TABLE."""
    if column not in _table_columns(connection, table):
        connection.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}"))


def _migrate_v2_columns(connection) -> None:
    """Apply additive v2 columns while preserving every existing row."""
    _ensure_column(connection, "messages", "meta_json", "TEXT NOT NULL DEFAULT '{}'")
    _ensure_column(connection, "agents", "last_seen_seq", "INTEGER NOT NULL DEFAULT 0")
    _ensure_column(connection, "agents", "persona_synced_at", "DATETIME")
    _ensure_column(connection, "agents", "identity_vibe", "VARCHAR(120) NOT NULL DEFAULT ''")
    _ensure_column(connection, "agents", "session_mode", "TEXT NOT NULL DEFAULT 'side_chat'")
    _ensure_column(connection, "agents", "proactive_target", "TEXT NOT NULL DEFAULT 'dm'")
    _ensure_column(connection, "agents", "proactive_channel_id", "INTEGER")
    _ensure_column(connection, "agents", "quota_percent_used", "FLOAT")
    _ensure_column(connection, "agents", "quota_status", "VARCHAR(24)")
    _ensure_column(connection, "agents", "quota_topup_balance", "INTEGER")
    _ensure_column(connection, "agents", "quota_resets_at", "INTEGER")
    _ensure_column(connection, "agents", "quota_checked_at", "DATETIME")
    _ensure_column(connection, "agents", "llm_base_url", "VARCHAR(512)")
    _ensure_column(connection, "agents", "llm_api_key_enc", "TEXT")
    _ensure_column(connection, "agents", "custom_avatar_file_id", "VARCHAR(64)")
    _ensure_column(connection, "agents", "custom_avatar_updated_at", "DATETIME")
    _ensure_column(
        connection, "agents", "current_run_id",
        "INTEGER REFERENCES agent_runs(id) ON DELETE SET NULL",
    )
    _ensure_column(connection, "channel_members", "meta_session_id", "TEXT")
    _ensure_column(connection, "channel_members", "prompt_session_id", "TEXT")
    _ensure_column(connection, "channel_members", "prompt_context_hash", "VARCHAR(160)")
    _ensure_column(connection, "channels", "default_agent_id", "INTEGER REFERENCES agents(id) ON DELETE SET NULL")
    _ensure_column(connection, "channel_members", "channel_role", "VARCHAR(16) NOT NULL DEFAULT 'member'")
    _ensure_column(connection, "tasks", "thread_id", "INTEGER")
    _ensure_column(connection, "tasks", "source_message_id", "INTEGER REFERENCES messages(id) ON DELETE SET NULL")
    _ensure_column(connection, "channel_members", "last_read_message_id", "INTEGER NOT NULL DEFAULT 0")
    # Unified agent token expiry (#37); NULL = legacy row, no deadline
    # until its next rotation.
    _ensure_column(connection, "agent_api_tokens", "expires_at", "DATETIME")


def _migrate_task_contract_columns(connection) -> None:
    """Add contract and idempotency columns to legacy task tables."""
    _ensure_column(connection, "tasks", "expected_output", "TEXT")
    _ensure_column(connection, "tasks", "acceptance_criteria_json", "TEXT NOT NULL DEFAULT '[]'")
    _ensure_column(connection, "tasks", "idempotency_key", "VARCHAR(128)")
    _ensure_column(
        connection, "tasks", "depends_on_task_id", "INTEGER REFERENCES tasks(id) ON DELETE SET NULL"
    )
    _ensure_column(connection, "tasks", "review_mode", "VARCHAR(16) NOT NULL DEFAULT 'auto'")
    _ensure_column(connection, "tasks", "review_note", "TEXT")
    _ensure_column(connection, "tasks", "artifacts_json", "TEXT NOT NULL DEFAULT '[]'")
    _ensure_column(connection, "tasks", "checkpoint_json", "TEXT NOT NULL DEFAULT '{}'")
    _ensure_column(connection, "tasks", "attempt_count", "INTEGER NOT NULL DEFAULT 0")
    connection.execute(text(
        "CREATE UNIQUE INDEX IF NOT EXISTS ux_tasks_idempotency "
        "ON tasks (channel_id, created_by, idempotency_key) "
        "WHERE idempotency_key IS NOT NULL"
    ))


def _migrate_agent_run_columns(connection) -> None:
    """Add queue priority / interrupt linkage to legacy agent_runs tables."""
    _ensure_column(connection, "agent_runs", "priority", "INTEGER NOT NULL DEFAULT 0")
    _ensure_column(
        connection, "agent_runs", "interrupted_run_id",
        "INTEGER REFERENCES agent_runs(id) ON DELETE SET NULL",
    )


def _rebuild_table(table: str, transform) -> bool:
    """Rebuild one table with transformed DDL, preserving rows and indexes."""
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        ddl = conn.execute(text(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name=:t"
        ), {"t": table}).scalar()
        if not ddl:
            return False
        new_ddl = transform(str(ddl))
        if new_ddl is None or new_ddl == ddl:
            return False
        tmp = f"{table}_v2_tmp"
        new_ddl = re.sub(
            rf'CREATE TABLE\s+"?{table}"?', f"CREATE TABLE {tmp}", new_ddl, count=1
        )
        cols = [str(r[1]) for r in conn.execute(
            text(f"PRAGMA table_info({table})")).fetchall()]
        col_csv = ", ".join(cols)
        idx_sqls = [
            str(r[0]) for r in conn.execute(text(
                "SELECT sql FROM sqlite_master WHERE type='index' "
                "AND tbl_name=:t AND sql IS NOT NULL"
            ), {"t": table}).fetchall()
        ]
        conn.execute(text("PRAGMA foreign_keys=OFF"))
        try:
            conn.execute(text("BEGIN"))
            conn.execute(text(new_ddl))
            conn.execute(text(
                f"INSERT INTO {tmp} ({col_csv}) SELECT {col_csv} FROM {table}"))
            conn.execute(text(f"DROP TABLE {table}"))
            conn.execute(text(f"ALTER TABLE {tmp} RENAME TO {table}"))
            for idx_sql in idx_sqls:
                conn.execute(text(idx_sql))
            conn.execute(text("COMMIT"))
        except Exception:
            conn.execute(text("ROLLBACK"))
            raise
        finally:
            conn.execute(text("PRAGMA foreign_keys=ON"))
    return True


def _agent_runs_ddl(ddl: str) -> str | None:
    """Drop the all-status unique constraint; ensure interrupted is allowed.

    Uniqueness now lives in a partial index over active statuses only, so a
    terminal run remains as history and retries create a fresh run.
    """
    new = ddl
    if "'interrupted'" not in new and "ck_agent_runs_status" in new:
        new = new.replace("'cancelled')", "'cancelled', 'interrupted')", 1)
    new = re.sub(
        r",\s*CONSTRAINT\s+uq_agent_runs_trigger_agent\s+UNIQUE\s*\([^)]*\)",
        "", new,
    )
    new = re.sub(
        r"CONSTRAINT\s+uq_agent_runs_trigger_agent\s+UNIQUE\s*\([^)]*\)\s*,",
        "", new,
    )
    return new if new != ddl else None


def _tasks_ddl(ddl: str) -> str | None:
    """Allow the explicit rejected task status in the legacy check."""
    if "'rejected'" in ddl or "ck_tasks_status" not in ddl:
        return None
    return ddl.replace("'cancelled')", "'cancelled', 'rejected')", 1)


def _migrate_state_machine() -> None:
    """Rebuild legacy tables, then backfill rejected / current_run_id."""
    _rebuild_table("agent_runs", _agent_runs_ddl)
    _rebuild_table("tasks", _tasks_ddl)
    with engine.begin() as connection:
        connection.execute(text(
            "CREATE UNIQUE INDEX IF NOT EXISTS ux_agent_runs_trigger_agent_active "
            "ON agent_runs (trigger_message_id, agent_id) "
            "WHERE status IN ('queued', 'running', 'waiting_approval')"
        ))
        # Legacy rejected tickets were pending + an 已打回 current_step prefix.
        connection.execute(text(
            "UPDATE tasks SET status='rejected' "
            "WHERE status='pending' AND current_step LIKE '已打回%'"
        ))
        connection.execute(text(
            "UPDATE agents SET current_run_id=("
            "SELECT id FROM agent_runs WHERE agent_id=agents.id "
            "AND status IN ('running', 'waiting_approval') "
            "ORDER BY id DESC LIMIT 1) WHERE current_run_id IS NULL"
        ))


def _migrate_messages_msg_type_check() -> None:
    """Rebuild legacy v1 messages table when ck_messages_msg_type lacks secret_receipt."""
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        ddl = conn.execute(text("SELECT sql FROM sqlite_master WHERE type='table' AND name='messages'")).scalar()
        if not ddl or "'approval', 'system', 'secret_receipt'" in ddl or "ck_messages_msg_type" not in ddl:
            return
        new_ddl = ddl.replace("'agent', 'system', 'secret_receipt')", "'agent', 'system')")
        new_ddl = new_ddl.replace("'approval', 'system')", "'approval', 'system', 'secret_receipt')", 1)
        new_ddl = re.sub(r'CREATE TABLE\s+"?messages"?', "CREATE TABLE messages_v2_tmp", new_ddl, count=1)
        cols = [str(r[1]) for r in conn.execute(text("PRAGMA table_info(messages)")).fetchall()]
        col_csv = ", ".join(cols)
        idx_sqls = [
            str(r[0]) for r in conn.execute(text(
                "SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name='messages' AND sql IS NOT NULL"
            )).fetchall()
        ]
        conn.execute(text("PRAGMA foreign_keys=OFF"))
        try:
            conn.execute(text("BEGIN"))
            conn.execute(text(new_ddl))
            conn.execute(text(f"INSERT INTO messages_v2_tmp ({col_csv}) SELECT {col_csv} FROM messages"))
            conn.execute(text("DROP TABLE messages"))
            conn.execute(text("ALTER TABLE messages_v2_tmp RENAME TO messages"))
            for idx_sql in idx_sqls:
                conn.execute(text(idx_sql))
            conn.execute(text("COMMIT"))
        except Exception:
            conn.execute(text("ROLLBACK"))
            raise
        finally:
            conn.execute(text("PRAGMA foreign_keys=ON"))


def _create_soul_proposals_table(connection) -> None:
    """Create the v1.4 soul proposal table outside Base.metadata."""
    connection.execute(text(
        "CREATE TABLE IF NOT EXISTS soul_proposals ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "agent_id INTEGER NOT NULL, "
        "channel_id INTEGER, "
        "target_file VARCHAR(32) NOT NULL DEFAULT 'SOUL.md', "
        "title VARCHAR(160) NOT NULL, "
        "reason TEXT NOT NULL DEFAULT '', "
        "proposed_content TEXT NOT NULL, "
        "diff_preview TEXT NOT NULL DEFAULT '', "
        "status VARCHAR(24) NOT NULL DEFAULT 'pending', "
        "reviewed_by VARCHAR(64), "
        "review_note TEXT NOT NULL DEFAULT '', "
        "created_at TEXT NOT NULL, "
        "reviewed_at TEXT)"
    ))


def _create_v11_tables(connection) -> None:
    """Create v1.1 tables outside Base.metadata for legacy table-count compatibility."""
    connection.execute(text(
        "CREATE TABLE IF NOT EXISTS scheduled_jobs ("
        "id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT, "
        "channel_id INTEGER NOT NULL, target_agent_id INTEGER, "
        "destination_type VARCHAR(16) NOT NULL DEFAULT 'main', destination_channel_id INTEGER, "
        "title VARCHAR(120) NOT NULL, prompt TEXT NOT NULL, "
        "schedule_type VARCHAR(16) NOT NULL DEFAULT 'once' "
        "CHECK (schedule_type IN ('once', 'interval', 'daily')), "
        "run_at DATETIME, interval_seconds INTEGER "
        "CHECK (interval_seconds IS NULL OR interval_seconds >= 10), "
        "daily_time VARCHAR(8), timezone VARCHAR(64) NOT NULL DEFAULT 'Asia/Shanghai', "
        "enabled BOOLEAN NOT NULL DEFAULT 1, next_run_at DATETIME, claimed_until DATETIME, "
        "last_run_at DATETIME, "
        "last_status VARCHAR(8) CHECK (last_status IS NULL OR last_status IN ('ok', 'error')), "
        "last_error TEXT, created_at DATETIME NOT NULL, "
        "FOREIGN KEY(channel_id) REFERENCES channels(id) ON DELETE CASCADE, "
        "FOREIGN KEY(target_agent_id) REFERENCES agents(id) ON DELETE SET NULL)"
    ))
    connection.execute(text(
        "CREATE TABLE IF NOT EXISTS role_presets ("
        "id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT, key VARCHAR(64) NOT NULL UNIQUE, "
        "label VARCHAR(64) NOT NULL, role VARCHAR(32) NOT NULL DEFAULT 'member', "
        "default_name VARCHAR(64) NOT NULL DEFAULT '', tagline VARCHAR(255) NOT NULL DEFAULT '', "
        "tags_json TEXT NOT NULL DEFAULT '[]', accent VARCHAR(32) NOT NULL DEFAULT '#7c5cff', "
        "prompt TEXT NOT NULL DEFAULT '', created_at DATETIME NOT NULL)"
    ))
    connection.execute(text(
        "CREATE TABLE IF NOT EXISTS playbooks ("
        "id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT, name VARCHAR(64) NOT NULL, "
        "description VARCHAR(255) NOT NULL DEFAULT '', icon VARCHAR(32) NOT NULL DEFAULT 'book', "
        "builtin BOOLEAN NOT NULL DEFAULT 0, steps_json TEXT NOT NULL DEFAULT '[]', "
        "created_by VARCHAR(64) NOT NULL DEFAULT 'system', created_at DATETIME NOT NULL)"
    ))
    _create_soul_proposals_table(connection)
    _ensure_column(connection, "scheduled_jobs", "last_error", "TEXT")
    _ensure_column(connection, "scheduled_jobs", "claimed_until", "DATETIME")
    _ensure_column(connection, "scheduled_jobs", "destination_type", "TEXT NOT NULL DEFAULT 'main'")
    _ensure_column(connection, "scheduled_jobs", "destination_channel_id", "INTEGER")
    for statement in (
        "CREATE INDEX IF NOT EXISTS ix_scheduled_jobs_channel_id ON scheduled_jobs (channel_id)",
        "CREATE INDEX IF NOT EXISTS ix_scheduled_jobs_target_agent_id ON scheduled_jobs (target_agent_id)",
        "CREATE INDEX IF NOT EXISTS ix_scheduled_jobs_destination_channel_id ON scheduled_jobs (destination_channel_id)",
        "CREATE INDEX IF NOT EXISTS ix_scheduled_jobs_next_run_at ON scheduled_jobs (next_run_at)",
        "CREATE UNIQUE INDEX IF NOT EXISTS ix_role_presets_key ON role_presets (key)",
        "CREATE UNIQUE INDEX IF NOT EXISTS ix_playbooks_name ON playbooks (name)",
        "CREATE INDEX IF NOT EXISTS ix_agent_runs_channel_status ON agent_runs (channel_id, status)",
        "CREATE INDEX IF NOT EXISTS ix_agent_runs_agent_status ON agent_runs (agent_id, status)",
        "CREATE INDEX IF NOT EXISTS ix_messages_channel_id_id ON messages (channel_id, id)",
    ):
        connection.execute(text(statement))


def _backfill_session_bindings(connection) -> None:
    """Copy legacy per-channel Muse sessions into scoped session bindings."""
    if "agent_session_bindings" not in {
        str(row[0]) for row in connection.execute(
            text("SELECT name FROM sqlite_master WHERE type='table'")
        ).fetchall()
    }:
        return
    connection.execute(text(
        "INSERT OR IGNORE INTO agent_session_bindings "
        "(agent_id, channel_id, scope_type, scope_id, meta_session_id, "
        "prompt_session_id, prompt_context_hash, created_at, updated_at) "
        "SELECT agent_id, channel_id, 'channel', channel_id, meta_session_id, "
        "prompt_session_id, prompt_context_hash, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP "
        "FROM channel_members WHERE meta_session_id IS NOT NULL "
        "OR prompt_session_id IS NOT NULL"
    ))


def _migrate_one_supervisor_per_channel(connection) -> None:
    """Demote legacy duplicate supervisors, then enforce one per channel.

    The earliest supervisor-role member of each channel keeps the role
    (matching channel_supervisor()'s tie-break); later duplicates become
    plain members and the demotion is audit-logged, never silent. Where
    the legacy default agent and supervisor role point at different
    people, the role is aligned to the default agent -- the person
    routing and the shared workspace already obeyed -- so stored state
    matches the one determination instead of diverging from it.
    """
    duplicates = connection.execute(text(
        "SELECT id, channel_id, agent_id FROM channel_members "
        "WHERE channel_role = 'supervisor' AND id NOT IN ("
        "  SELECT MIN(id) FROM channel_members "
        "  WHERE channel_role = 'supervisor' GROUP BY channel_id)"
    )).fetchall()
    for member_id, channel_id, agent_id in duplicates:
        connection.execute(
            text("UPDATE channel_members SET channel_role = 'member' "
                 "WHERE id = :id"),
            {"id": member_id},
        )
        from app.core.logging_config import audit

        audit("channel.supervisor_demoted_duplicate", actor="migration",
              channel_id=channel_id, agent_id=agent_id)
    tables = {str(row[0]) for row in connection.execute(text(
        "SELECT name FROM sqlite_master WHERE type='table'")).fetchall()}
    if "channels" in tables:
        divergent = connection.execute(text(
            "SELECT c.id, c.default_agent_id, m.agent_id FROM channels c "
            "JOIN channel_members m ON m.channel_id = c.id "
            "AND m.channel_role = 'supervisor' "
            "WHERE c.default_agent_id IS NOT NULL "
            "AND m.agent_id != c.default_agent_id AND EXISTS ("
            "  SELECT 1 FROM channel_members d WHERE d.channel_id = c.id "
            "  AND d.agent_id = c.default_agent_id "
            "  AND d.channel_role != 'observer')"
        )).fetchall()
        for channel_id, default_agent_id, role_agent_id in divergent:
            connection.execute(text(
                "UPDATE channel_members SET channel_role = 'member' "
                "WHERE channel_id = :ch AND channel_role = 'supervisor'"),
                {"ch": channel_id})
            connection.execute(text(
                "UPDATE channel_members SET channel_role = 'supervisor' "
                "WHERE channel_id = :ch AND agent_id = :agent"),
                {"ch": channel_id, "agent": default_agent_id})
            from app.core.logging_config import audit

            audit("channel.supervisor_aligned_to_default", actor="migration",
                  channel_id=channel_id,
                  supervisor_agent_id=default_agent_id,
                  previous_supervisor_agent_id=role_agent_id)
    connection.execute(text(
        "CREATE UNIQUE INDEX IF NOT EXISTS ux_channel_members_one_supervisor "
        "ON channel_members (channel_id) WHERE channel_role = 'supervisor'"
    ))


def _migration_baseline_columns(connection) -> None:
    connection.execute(text(
        "CREATE TABLE IF NOT EXISTS app_settings ("
        "key TEXT PRIMARY KEY, value_json TEXT NOT NULL, updated_at DATETIME NOT NULL)"
    ))
    _migrate_v2_columns(connection)
    _migrate_agent_run_columns(connection)
    _migrate_task_contract_columns(connection)


def _migration_v11_tables(connection) -> None:
    _create_v11_tables(connection)
    _backfill_session_bindings(connection)


def _migrate_p0_context_columns(connection) -> None:
    """Add P0 correlation/backoff columns: interaction run/thread + cookie refresh state.

    Pure additive ALTER TABLE ADD COLUMN plus indexes, so it is safe and
    idempotent on both fresh and upgraded databases.
    """
    _ensure_column(connection, "agents", "cookie_refresh_json", "TEXT NOT NULL DEFAULT '{}'")
    _ensure_column(
        connection, "interaction_requests", "run_id",
        "INTEGER REFERENCES agent_runs(id) ON DELETE SET NULL",
    )
    _ensure_column(connection, "interaction_requests", "thread_id", "INTEGER")
    for statement in (
        "CREATE INDEX IF NOT EXISTS ix_interaction_requests_task_id "
        "ON interaction_requests (task_id)",
        "CREATE INDEX IF NOT EXISTS ix_interaction_requests_task_id_status "
        "ON interaction_requests (task_id, status)",
        "CREATE INDEX IF NOT EXISTS ix_interaction_requests_run_id "
        "ON interaction_requests (run_id)",
        "CREATE INDEX IF NOT EXISTS ix_interaction_requests_thread_id "
        "ON interaction_requests (thread_id)",
    ):
        connection.execute(text(statement))


# Ordered, append-only schema migrations. Every step must stay
# idempotent: a legacy database with no schema_version rows runs them
# all once to establish the baseline, and a step that fails midway is
# retried on next startup. Never renumber or edit a shipped entry --
# add the next version instead. Steps taking a connection run inside
# the recording transaction; steps taking none manage their own
# connections (table rebuilds) and are recorded right after success.
MIGRATIONS: tuple[tuple[int, str, object], ...] = (
    (1, "baseline-v2-columns", _migration_baseline_columns),
    (2, "v11-tables-and-session-bindings", _migration_v11_tables),
    (3, "one-supervisor-per-channel", _migrate_one_supervisor_per_channel),
    (4, "messages-msg-type-check", _migrate_messages_msg_type_check),
    (5, "unified-state-machine", _migrate_state_machine),
    (6, "p0-interaction-context-and-cookie-refresh", _migrate_p0_context_columns),
)
LATEST_SCHEMA_VERSION = MIGRATIONS[-1][0]


def _ensure_schema_version_table(connection) -> None:
    connection.execute(text(
        "CREATE TABLE IF NOT EXISTS schema_version ("
        "version INTEGER PRIMARY KEY, name TEXT NOT NULL, "
        "applied_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP)"
    ))


def current_schema_version() -> int:
    """Highest applied schema version; 0 before any migration ran."""
    with engine.connect() as connection:
        tables = {str(row[0]) for row in connection.execute(text(
            "SELECT name FROM sqlite_master WHERE type='table'")).fetchall()}
        if "schema_version" not in tables:
            return 0
        value = connection.execute(
            text("SELECT MAX(version) FROM schema_version")).scalar()
        return int(value or 0)


def init_db() -> None:
    """Create ORM tables, then apply pending schema migrations in order.

    A pre-existing database with pending migrations gets a pre-upgrade
    snapshot first (backup_service); snapshot failure stops startup
    instead of migrating without a rollback point. A database newer
    than this code also stops startup: silently running old code
    against a newer schema is how data gets corrupted.
    """
    import app.models  # noqa: F401  (registers all mappers)

    with engine.connect() as connection:
        preexisting = {str(row[0]) for row in connection.execute(text(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%'")).fetchall()}
    fresh = not preexisting
    Base.metadata.create_all(bind=engine)
    with engine.begin() as connection:
        _ensure_schema_version_table(connection)
        applied = {int(row[0]) for row in connection.execute(
            text("SELECT version FROM schema_version")).fetchall()}
    current = max(applied, default=0)
    if current > LATEST_SCHEMA_VERSION:
        raise RuntimeError(
            f"数据库 schema 版本 {current} 高于当前代码支持的 "
            f"{LATEST_SCHEMA_VERSION}，已停止启动；请升级代码或恢复旧快照。")
    pending = [m for m in MIGRATIONS if m[0] not in applied]
    if pending and not fresh:
        from app.services import backup_service

        backup_service.snapshot_before_schema_migration(
            current, LATEST_SCHEMA_VERSION)
    for version, name, step in pending:
        if step.__code__.co_argcount:  # type: ignore[attr-defined]
            with engine.begin() as connection:
                step(connection)  # type: ignore[operator]
                connection.execute(
                    text("INSERT INTO schema_version (version, name) "
                         "VALUES (:v, :n)"), {"v": version, "n": name})
        else:
            step()  # type: ignore[operator]
            with engine.begin() as connection:
                connection.execute(
                    text("INSERT INTO schema_version (version, name) "
                         "VALUES (:v, :n)"), {"v": version, "n": name})
        from app.core.logging_config import audit

        audit("schema.migration_applied", actor="migration",
              version=version, migration_name=name)
