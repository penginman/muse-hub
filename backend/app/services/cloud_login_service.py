"""On-demand isolated Chromium + Xvfb + x11vnc session manager for cloud Muse login."""

import asyncio
import contextlib
import logging
import os
import secrets
import shutil
import subprocess
import time
from urllib.parse import urlparse
from dataclasses import dataclass, field

from app.core.config import settings
from app.core.db import SessionLocal
from app.core.exceptions import ConflictError, NotFoundError
from app.core.security import decrypt_secret
from app.models import Agent
from app.services import notification_service
from app.services.cloud_login_cdp import (
    clear_stale_singleton_locks,
    fetch_cdp_muse_cookies,
    find_chromium_binary,
    has_profile,
    inject_cdp_muse_cookies,
    navigate_cdp_page,
    pick_free_port,
    profile_dir,
    save_captured_cookies,
    split_proxy_credentials,
    start_cdp_proxy_auth,
)

logger = logging.getLogger("muse.cloud_login")
SESSION_TIMEOUT_SECONDS = 600
MAX_CONCURRENT_SESSIONS = 3


def _safe_start_url(url: str | None) -> str:
    """Allow only Muse-hosted credential links as a custom browser start page."""
    if not url:
        return "https://muse.ai/"
    host = (urlparse(url).hostname or "").lower()
    allowed = host == "muse.ai" or host.endswith(".muse.ai") or host == "agent.meta.ai" or host.endswith(".meta.ai")
    if urlparse(url).scheme != "https" or not allowed:
        raise ConflictError("云端浏览器仅允许打开 Muse 链接")
    return url


@dataclass
class CloudLoginSession:
    token: str
    agent_id: int
    handle: str
    display_num: int
    vnc_port: int
    cdp_port: int
    mode: str = "login"
    status: str = "starting"
    message: str = "正在启动云端隔离浏览器..."
    procs: list[subprocess.Popen] = field(default_factory=list)
    watcher_task: asyncio.Task | None = None
    proxy_auth_task: asyncio.Task | None = None


_by_token: dict[str, CloudLoginSession] = {}
_by_agent: dict[int, CloudLoginSession] = {}
_used_displays: set[int] = set()


def _vnc_url(token: str) -> str:
    return f"/novnc/vnc.html?autoconnect=true&resize=scale&path=api/cloud-login/ws/{token}"


def _session_dict(session: CloudLoginSession | None, agent_id: int) -> dict:
    if session is None:
        return {
            "active": False, "agent_id": agent_id, "status": "idle",
            "message": "", "session_token": None, "vnc_url": None,
            "has_profile": has_profile(agent_id),
        }
    active = session.status in ("starting", "waiting_login")
    return {
        "active": active, "agent_id": session.agent_id, "mode": session.mode, "status": session.status,
        "message": session.message, "session_token": session.token if active else None,
        "vnc_url": _vnc_url(session.token) if active else None,
        "has_profile": has_profile(agent_id),
    }


def _concurrency_detail(active: list[CloudLoginSession]) -> str:
    """Explain which members occupy the cloud-browser slots and what to do next."""
    holders = "、".join(f"@{session.handle}" for session in active[:MAX_CONCURRENT_SESSIONS])
    return (
        f"云端浏览器已达并发上限（{MAX_CONCURRENT_SESSIONS} 个）：{holders} 正在使用。"
        "请先关闭其中一个云端窗口，或等待其登录完成后重试。"
    )


def _kill_procs(session: CloudLoginSession) -> None:
    """Terminate Chromium first (so profile flushes), then VNC and Xvfb."""
    for proc in reversed(session.procs):
        if proc.poll() is None:
            with contextlib.suppress(Exception):
                proc.terminate()
    for proc in reversed(session.procs):
        if proc.poll() is None:
            with contextlib.suppress(Exception):
                proc.wait(timeout=3)
        if proc.poll() is None:
            with contextlib.suppress(Exception):
                proc.kill()
    session.procs.clear()
    _used_displays.discard(session.display_num)


def _cleanup_session(session: CloudLoginSession, final_status: str, message: str) -> None:
    session.status = final_status
    session.message = message
    if session.proxy_auth_task and not session.proxy_auth_task.done():
        session.proxy_auth_task.cancel()
    _kill_procs(session)
    _by_token.pop(session.token, None)


def _allocate_display() -> int:
    for num in range(90, 110):
        if num not in _used_displays:
            _used_displays.add(num)
            return num
    raise ConflictError("云端登录窗口数量已达上限")


def _spawn_browser_stack(display_num: int, vnc_port: int, cdp_port: int, agent_id: int, proxy: str, start_url: str = "https://muse.ai/") -> list[subprocess.Popen]:
    """Start isolated Xvfb, localhost-only x11vnc and Chromium."""
    chromium = find_chromium_binary()
    xvfb = shutil.which("Xvfb")
    x11vnc = shutil.which("x11vnc")
    if not (chromium and xvfb and x11vnc):
        raise ConflictError("当前运行环境未启用云端浏览器（需在 Docker 容器内使用）")
    pdir = profile_dir(agent_id)
    pdir.mkdir(parents=True, exist_ok=True)
    # 手动登录同样先清理旧容器/死 PID 留下的 SingletonLock，避免被残锁挡住。
    if not clear_stale_singleton_locks(pdir):
        raise ConflictError("该账号的浏览器 profile 正被运行中的浏览器占用，请先关闭现有窗口后重试")
    env = {**os.environ, "DISPLAY": f":{display_num}"}
    p_xvfb = subprocess.Popen(
        [xvfb, f":{display_num}", "-screen", "0", "1280x820x24", "-ac"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    time.sleep(0.3)
    procs: list[subprocess.Popen] = [p_xvfb]
    openbox = shutil.which("openbox")
    if openbox:
        procs.append(subprocess.Popen([openbox], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env))
        time.sleep(0.2)
    p_vnc = subprocess.Popen(
        [x11vnc, "-display", f":{display_num}", "-rfbport", str(vnc_port),
         "-nopw", "-localhost", "-forever", "-shared", "-xkb", "-repeat",
         "-noxdamage", "-wait", "10", "-defer", "10", "-quiet"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env,
    )
    procs.append(p_vnc)
    chrome_args = [
        chromium, f"--user-data-dir={pdir}", f"--remote-debugging-port={cdp_port}",
        "--remote-debugging-address=127.0.0.1", "--no-sandbox", "--disable-dev-shm-usage",
        "--disable-gpu", "--no-first-run", "--no-default-browser-check",
        "--start-maximized", "--window-position=0,0", "--window-size=1280,820",
    ]
    if proxy:
        chrome_args.append(f"--proxy-server={proxy}")
    chrome_args.append(start_url)
    procs.append(subprocess.Popen(chrome_args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env))
    return procs


async def _watch_session(session: CloudLoginSession) -> None:
    """Poll CDP cookies: auto-close on capture in login mode, or keep open in browse mode."""
    await asyncio.sleep(1.5)
    is_browse = session.mode == "browse"
    session.status = "waiting_login"
    session.message = (
        f"已打开 @{session.handle} 官方 Muse 独立网页（不会自动关闭，可自由直聊）"
        if is_browse
        else "请在云端浏览器中登录 muse.ai，登录成功后将自动抓取 Cookie 并关闭窗口"
    )
    timeout = 1800 if is_browse else SESSION_TIMEOUT_SECONDS
    deadline = asyncio.get_running_loop().time() + timeout
    saved_once = False
    try:
        while asyncio.get_running_loop().time() < deadline:
            if session.procs and session.procs[-1].poll() is not None:
                _cleanup_session(session, "closed", "云端浏览器已关闭")
                return
            if not is_browse or not saved_once:
                cookie = await fetch_cdp_muse_cookies(session.cdp_port)
                if cookie and await save_captured_cookies(session.agent_id, cookie, "云端同步登录态"):
                    saved_once = True
                    if not is_browse:
                        await asyncio.sleep(1.2)
                        _cleanup_session(session, "captured", f"已自动捕获 @{session.handle} 登录态并上线")
                        return
            await asyncio.sleep(3.0 if is_browse else 2.0)
        _cleanup_session(session, "failed", "会话超时，云端窗口已自动回收")
    except asyncio.CancelledError:
        _cleanup_session(session, "closed", "已手动关闭云端窗口")
        raise


def _decrypt_seed_cookie(cookie_enc: str | None) -> str | None:
    """Safely decrypt a saved Muse cookie before spawning a credential browser."""
    if not cookie_enc:
        return None
    try:
        return decrypt_secret(cookie_enc)
    except Exception as error:  # noqa: BLE001
        logger.warning("Muse cookie decrypt failed for cloud browser: %s", type(error).__name__)
        return None


async def _maybe_seed_cookies(cdp_port: int, cookie_enc: str | None, safe_url: str) -> None:
    """Inject an agent's saved Muse cookie into a cloud browser before opening a card link."""
    if not settings.enable_cdp_cookie_injection:
        return
    cookie_header = _decrypt_seed_cookie(cookie_enc)
    if cookie_header:
        await inject_cdp_muse_cookies(cdp_port, cookie_header, safe_url)


async def start_session(agent_id: int, mode: str = "login", reset_profile: bool = False, start_url: str | None = None) -> dict:
    """Start an isolated cloud browser session ('login' auto-closes; 'browse' stays open)."""
    clean_mode = "browse" if mode == "browse" else "login"
    with SessionLocal() as db:
        agent = db.get(Agent, agent_id)
        if agent is None:
            raise NotFoundError(f"智能体 {agent_id} 不存在")
        if agent.transport != "muse_direct":
            raise ConflictError("仅 muse_direct 直连成员支持云端浏览器")
        handle = agent.handle
        cookie_enc = agent.muse_cookie_enc
        proxy, proxy_auth = split_proxy_credentials(
            agent.muse_proxy_url or notification_service.get_default_proxy() or settings.muse_default_proxy or ""
        )
    await stop_session(agent_id)
    if reset_profile:
        shutil.rmtree(profile_dir(agent_id), ignore_errors=True)
    active_sessions = [s for s in _by_token.values() if s.status in ("starting", "waiting_login")]
    if len(active_sessions) >= MAX_CONCURRENT_SESSIONS:
        raise ConflictError(_concurrency_detail(active_sessions))
    display_num = _allocate_display()
    try:
        vnc_port = pick_free_port(5910, 5950)
        cdp_port = pick_free_port(9222, 9249)
        safe_url = _safe_start_url(start_url)
        seed_cookie = (
            _decrypt_seed_cookie(cookie_enc)
            if start_url and settings.enable_cdp_cookie_injection else None
        )
        procs = _spawn_browser_stack(
            display_num, vnc_port, cdp_port, agent_id, proxy,
            "about:blank" if (seed_cookie or proxy_auth) else safe_url,
        )
    except Exception:
        _used_displays.discard(display_num)
        raise
    proxy_auth_task = await start_cdp_proxy_auth(cdp_port, *proxy_auth) if proxy_auth else None
    if seed_cookie:
        await inject_cdp_muse_cookies(cdp_port, seed_cookie, safe_url)
    elif proxy_auth:
        await navigate_cdp_page(cdp_port, safe_url)
    token = secrets.token_urlsafe(24)
    session = CloudLoginSession(
        token=token, agent_id=agent_id, handle=handle, mode=clean_mode,
        display_num=display_num, vnc_port=vnc_port, cdp_port=cdp_port, procs=procs,
        proxy_auth_task=proxy_auth_task,
    )
    _by_token[token] = session
    _by_agent[agent_id] = session
    session.watcher_task = asyncio.create_task(_watch_session(session))
    await asyncio.sleep(0.8)
    return _session_dict(session, agent_id)


def get_status(agent_id: int) -> dict:
    return _session_dict(_by_agent.get(agent_id), agent_id)


def get_session_by_token(token: str) -> CloudLoginSession | None:
    session = _by_token.get(token)
    if session and session.status in ("starting", "waiting_login"):
        return session
    return None


async def stop_session(agent_id: int) -> dict:
    session = _by_agent.get(agent_id)
    if session is not None:
        if session.watcher_task and not session.watcher_task.done():
            session.watcher_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await session.watcher_task
        else:
            _cleanup_session(session, "closed", "已关闭云端登录窗口")
    return _session_dict(_by_agent.get(agent_id), agent_id)


async def type_text(agent_id: int, text: str, press_enter: bool = False) -> dict:
    """Inject text directly into the focused X11 input via xdotool (IME-safe)."""
    session = _by_agent.get(agent_id)
    if session is None or session.status not in ("starting", "waiting_login"):
        raise ConflictError("云端登录窗口未启动")
    xdotool = shutil.which("xdotool")
    if not xdotool:
        raise ConflictError("运行环境缺少 xdotool")
    env = {**os.environ, "DISPLAY": f":{session.display_num}"}
    await asyncio.to_thread(
        subprocess.run,
        [xdotool, "type", "--delay", "12", "--clearmodifiers", "--", text],
        env=env, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10,
    )
    if press_enter:
        await asyncio.to_thread(
            subprocess.run,
            [xdotool, "key", "--clearmodifiers", "Return"],
            env=env, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5,
        )
    return {"ok": True}


async def shutdown_all() -> None:
    for agent_id in list(_by_agent):
        await stop_session(agent_id)
