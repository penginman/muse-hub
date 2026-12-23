"""FastAPI application entrypoint and lifespan bootstrap."""

import asyncio
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.core.config import BACKEND_DIR, settings
from app.core.db import SessionLocal, init_db
from app.core.exceptions import register_exception_handlers
from app.core.log_filters import install_log_filters
from app.core.logging_config import RequestIdMiddleware, configure_logging
from app.core.security_headers import SecurityHeadersMiddleware
from app.routes import (
    artifacts_spaces, firewall_native, fleet_control_ext, muse_extensions, native_extras,
    realtime_sessions, spaces_ideas, subagents_browser, voice_avatar_diag, workspace_ext,
    fleet_control, fleet_memory, native_ops, vm_media_ops,
    agent_api, agent_bridge, agent_pull, agents, auth, channels, cloud_login, context, health, interactions, mcp, media, messages,
    openai_compat, overview, personal_memory, rules, playbooks, role_presets, scheduled_jobs, settings as settings_routes, soul_proposals, tasks,
    vm_screen, ws,
)
from app.services import agent_service, attachment_gc_service, backup_service, cloud_login_service, hosted_runner, interaction_service, muse_direct_runner, scheduler_service, task_service
from app.services.bootstrap import bootstrap_defaults, recover_orphaned_runs
from app.services.muse_direct_runtime import refresh as cookie_refresh_runtime


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Create tables, seed defaults and run the lease reaper."""
    # Snapshot before init_db() migrations when the version changed; a
    # failure stops startup visibly instead of migrating with no rollback.
    await asyncio.to_thread(backup_service.snapshot_before_upgrade_if_needed)
    init_db()
    backup_service.record_version_marker()
    with SessionLocal() as db:
        bootstrap_defaults(db)
        recover_orphaned_runs(db)
    reaper = asyncio.create_task(task_service.lease_reaper_loop())
    expirer = asyncio.create_task(interaction_service.expire_interactions_loop())
    runners = []
    if settings.enable_quota_refresh:
        runners.append(asyncio.create_task(agent_service.quota_refresh_loop()))
    if settings.enable_hosted_runner:
        runners.append(asyncio.create_task(
            hosted_runner.hosted_runner_loop(settings.hosted_runner_interval_seconds)
        ))
    if settings.enable_muse_direct_runner:
        runners.append(asyncio.create_task(
            muse_direct_runner.muse_direct_runner_loop(settings.muse_direct_runner_interval_seconds)
        ))
        if settings.muse_cookie_auto_refresh_enabled:
            runners.append(asyncio.create_task(cookie_refresh_runtime.cookie_refresh_loop()))
    if settings.enable_scheduler:
        runners.append(asyncio.create_task(
            scheduler_service.scheduler_loop(settings.scheduler_interval_seconds)
        ))
    if settings.enable_backup:
        runners.append(asyncio.create_task(backup_service.backup_loop()))
    if settings.enable_attachment_gc:
        runners.append(asyncio.create_task(attachment_gc_service.attachment_gc_loop()))
    try:
        yield
    finally:
        reaper.cancel()
        with suppress(asyncio.CancelledError):
            await reaper
        expirer.cancel()
        with suppress(asyncio.CancelledError):
            await expirer
        for runner in runners:
            runner.cancel()
        for runner in runners:
            with suppress(asyncio.CancelledError):
                await runner
        await cloud_login_service.shutdown_all()


def _cors_origins() -> list[str]:
    raw = settings.cors_origins.strip()
    if raw == "*" or not raw:
        return ["*"]
    return [origin.strip() for origin in raw.split(",") if origin.strip()]


def _resolve_static_dir() -> Path | None:
    """Resolve STATIC_DIR relative to backend/ when it contains index.html."""
    raw = settings.static_dir.strip()
    if not raw:
        return None
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = (BACKEND_DIR / path).resolve()
    return path if (path / "index.html").is_file() else None


def _mount_frontend(application: FastAPI) -> None:
    """Serve the built Vue SPA without intercepting /api or /mcp routes."""
    static_dir = _resolve_static_dir()
    if static_dir is None:
        return
    assets_dir = static_dir / "assets"
    if assets_dir.is_dir():
        application.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")
    novnc_dir = Path(settings.novnc_dir)
    if novnc_dir.is_dir():
        @application.get("/novnc/package.json", include_in_schema=False)
        def novnc_package_json():
            return {"name": "novnc", "version": "1.5.0"}

        application.mount("/novnc", StaticFiles(directory=str(novnc_dir)), name="novnc")
    index_file = static_dir / "index.html"

    @application.get("/{full_path:path}", include_in_schema=False)
    def spa_fallback(full_path: str):
        if full_path in ("api", "mcp", "novnc") or full_path.startswith(("api/", "mcp/", "novnc/")):
            raise HTTPException(status_code=404, detail="Not Found")
        candidate = (static_dir / full_path).resolve()
        if full_path and candidate.is_file() and static_dir in candidate.parents:
            return FileResponse(candidate)
        return FileResponse(index_file)


def _register_routers(application: FastAPI) -> None:
    """Attach every API router in a stable order."""
    application.include_router(health.router)
    application.include_router(overview.router)
    application.include_router(rules.router)
    application.include_router(auth.router)
    application.include_router(agents.router)
    application.include_router(agents.download_router)
    application.include_router(channels.router)
    application.include_router(channels.export_router)
    application.include_router(messages.router)
    application.include_router(scheduled_jobs.router)
    application.include_router(role_presets.router)
    application.include_router(playbooks.router)
    application.include_router(soul_proposals.router)
    application.include_router(openai_compat.router)
    application.include_router(media.router)
    application.include_router(tasks.router)
    application.include_router(context.router)
    application.include_router(personal_memory.router)
    application.include_router(interactions.router)
    application.include_router(agent_api.router)
    application.include_router(agent_bridge.router)
    application.include_router(agent_pull.router)
    application.include_router(mcp.router)
    application.include_router(ws.router)
    application.include_router(cloud_login.router)
    application.include_router(settings_routes.router)
    application.include_router(vm_screen.router)
    for module in (
        fleet_memory, native_ops, vm_media_ops, fleet_control,
        artifacts_spaces, fleet_control_ext, native_extras, workspace_ext,
        firewall_native, realtime_sessions, spaces_ideas, voice_avatar_diag, subagents_browser, muse_extensions,
    ):
        application.include_router(module.router)


def create_app() -> FastAPI:
    """Build the application with middleware, handlers and routers."""
    configure_logging(settings.log_level, settings.log_format)
    install_log_filters(settings.log_level)
    docs_enabled = settings.environment.lower() != "production"
    application = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        lifespan=lifespan,
        docs_url="/docs" if docs_enabled else None,
        redoc_url="/redoc" if docs_enabled else None,
        openapi_url="/openapi.json" if docs_enabled else None,
    )
    origins = _cors_origins()
    application.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=origins != ["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )
    application.add_middleware(SecurityHeadersMiddleware)
    application.add_middleware(RequestIdMiddleware)
    register_exception_handlers(application)
    _register_routers(application)
    _mount_frontend(application)
    return application


app = create_app()
