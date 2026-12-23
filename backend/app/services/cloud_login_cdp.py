"""CDP cookie extraction, validation and headless refresh for cloud Muse login."""

import asyncio
import json
import logging
import shutil
import socket
import subprocess
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import unquote, urlsplit, urlunsplit

import httpx
import websockets

from app.core.config import BACKEND_DIR, settings
from app.core.db import SessionLocal
from app.core.security import encrypt_secret
from app.models import Agent
from app.services import bridge_service, muse_direct_client, notification_service

logger = logging.getLogger("muse.cloud_login")

# Global headless Chromium mutex: at most ONE headless browser in this process.
# All entry points (auto loop, manual route, health-check gather) share this lock.
_HEADLESS_REFRESH_LOCK = asyncio.Lock()


def profile_dir(agent_id: int) -> Path:
    """Return the isolated Chromium profile directory for one Muse agent."""
    db_path = Path(settings.db_path).expanduser()
    if not db_path.is_absolute():
        db_path = (BACKEND_DIR / db_path).resolve()
    return db_path.parent / "profiles" / f"agent-{agent_id}"


def has_profile(agent_id: int) -> bool:
    """Report whether an agent already has a persisted Chromium profile on disk."""
    path = profile_dir(agent_id)
    return path.is_dir() and any(path.iterdir())


def find_chromium_binary() -> str | None:
    """Locate an installed Chromium/Chrome binary."""
    for name in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable"):
        binary = shutil.which(name)
        if binary:
            return binary
    return None


def pick_free_port(start: int, end: int) -> int:
    """Find an unused localhost TCP port in [start, end)."""
    for port in range(start, end):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            if sock.connect_ex(("127.0.0.1", port)) != 0:
                return port
    raise RuntimeError(f"端口段 {start}-{end} 已耗尽")


def split_proxy_credentials(proxy_url: str) -> tuple[str, tuple[str, str] | None]:
    """Make a Chromium-safe proxy URL and return its (username, password) separately."""
    raw = (proxy_url or "").strip()
    if not raw:
        return "", None
    parts = urlsplit(raw)
    if parts.scheme.lower() not in ("http", "https") or parts.username is None:
        return raw, None
    host = parts.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    port = f":{parts.port}" if parts.port is not None else ""
    clean = urlunsplit((parts.scheme, f"{host}{port}", "", "", ""))
    return clean, (unquote(parts.username), unquote(parts.password or ""))


def _fetch_auth_reply(message: dict, username: str, password: str) -> dict | None:
    """Return the CDP answer for a Fetch event, supplying proxy auth when challenged."""
    method = message.get("method")
    params = message.get("params") or {}
    request_id = params.get("requestId")
    if not request_id:
        return None
    if method == "Fetch.requestPaused":
        return {"method": "Fetch.continueRequest", "params": {"requestId": request_id}}
    if method != "Fetch.authRequired":
        return None
    challenge = params.get("authChallenge") or {}
    if challenge.get("source") == "Proxy":
        response = {"response": "ProvideCredentials", "username": username, "password": password}
    else:
        response = {"response": "Default"}
    return {"method": "Fetch.continueWithAuth",
            "params": {"requestId": request_id, "authChallengeResponse": response}}


async def _wait_page_ws_url(cdp_port: int, attempts: int = 20) -> str | None:
    """Wait for the Chromium page target's CDP websocket URL."""
    async with httpx.AsyncClient(timeout=1.5) as client:
        for _ in range(attempts):
            try:
                pages = (await client.get(f"http://127.0.0.1:{cdp_port}/json/list")).json()
                for page in pages if isinstance(pages, list) else []:
                    if isinstance(page, dict) and page.get("type") == "page" and page.get("webSocketDebuggerUrl"):
                        return str(page["webSocketDebuggerUrl"])
            except Exception:  # noqa: BLE001
                pass
            await asyncio.sleep(0.25)
    return None


async def run_cdp_proxy_auth(cdp_port: int, username: str, password: str,
                             ready: asyncio.Event | None = None) -> None:
    """Serve CDP Fetch proxy-auth challenges until this task is cancelled."""
    while True:
        try:
            ws_url = await _wait_page_ws_url(cdp_port)
            if not ws_url:
                await asyncio.sleep(0.25)
                continue
            async with websockets.connect(ws_url, open_timeout=3, close_timeout=2,
                                           max_size=4_000_000) as ws:
                await ws.send(json.dumps({"id": 1, "method": "Fetch.enable",
                                          "params": {"handleAuthRequests": True}}))
                if ready is not None:
                    ready.set()
                next_id = 2
                async for raw in ws:
                    reply = _fetch_auth_reply(json.loads(raw), username, password)
                    if reply is not None:
                        reply["id"] = next_id
                        next_id += 1
                        await ws.send(json.dumps(reply))
            await asyncio.sleep(0.25)
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001
            logger.debug("CDP proxy-auth listener reconnecting on %s: %s", cdp_port, type(error).__name__)
            await asyncio.sleep(0.25)


async def start_cdp_proxy_auth(cdp_port: int, username: str, password: str) -> asyncio.Task:
    """Start the CDP proxy-auth listener and briefly wait until Fetch is enabled."""
    ready = asyncio.Event()
    task = asyncio.create_task(run_cdp_proxy_auth(cdp_port, username, password, ready))
    try:
        await asyncio.wait_for(ready.wait(), timeout=3.0)
    except asyncio.TimeoutError:
        logger.warning("CDP proxy-auth listener was not ready on port %s", cdp_port)
    return task


async def navigate_cdp_page(cdp_port: int, url: str) -> bool:
    """Navigate the existing page target to retry a request after proxy auth is ready."""
    ws_url = await _wait_page_ws_url(cdp_port, attempts=10)
    if not ws_url:
        return False
    await _cdp_send(ws_url, "Page.navigate", {"url": url})
    return True


def _extract_muse_cookie_header(cookies: list[dict]) -> str | None:
    """Build a Cookie header from CDP cookies when a non-empty hatch_sess exists."""
    muse_items = [
        item for item in cookies
        if isinstance(item, dict)
        and str(item.get("domain") or "").lstrip(".").lower().endswith("muse.ai")
        and item.get("name")
        and item.get("value")
    ]
    if not any(item["name"] == "hatch_sess" for item in muse_items):
        return None
    dedup: dict[str, str] = {}
    for item in muse_items:
        dedup[str(item["name"])] = str(item["value"])
    return "; ".join(f"{k}={v}" for k, v in dedup.items())


async def _cdp_call(ws_url: str, method: str) -> list[dict]:
    """Invoke a single CDP method and return its cookies list."""
    async with websockets.connect(ws_url, open_timeout=3, close_timeout=2, max_size=4_000_000) as ws:
        await ws.send(json.dumps({"id": 1, "method": method}))
        for _ in range(10):
            raw = await asyncio.wait_for(ws.recv(), timeout=3)
            data = json.loads(raw)
            if data.get("id") == 1:
                result = data.get("result") or {}
                return result.get("cookies") if isinstance(result.get("cookies"), list) else []
    return []


def _parse_cookie_header(cookie_header: str) -> list[tuple[str, str]]:
    """Parse a Cookie header into unique name/value pairs, keeping the last value."""
    pairs: dict[str, str] = {}
    for part in (cookie_header or "").split(";"):
        name, sep, value = part.partition("=")
        name, value = name.strip(), value.strip()
        if sep and name and value:
            pairs[name] = value
    return list(pairs.items())


async def _cdp_send(ws_url: str, method: str, params: dict | None = None) -> dict:
    """Send one CDP command and return its response payload."""
    async with websockets.connect(ws_url, open_timeout=3, close_timeout=2, max_size=4_000_000) as ws:
        await ws.send(json.dumps({"id": 1, "method": method, "params": params or {}}))
        for _ in range(10):
            raw = await asyncio.wait_for(ws.recv(), timeout=3)
            data = json.loads(raw)
            if data.get("id") == 1:
                return data
    return {}


async def inject_cdp_muse_cookies(cdp_port: int, cookie_header: str, target_url: str | None = None) -> bool:
    """Inject Muse cookies into a fresh cloud Chromium, then open the credential target."""
    if not settings.enable_cdp_cookie_injection:
        logger.info("CDP cookie injection disabled (ENABLE_CDP_COOKIE_INJECTION=false); skipping")
        return False
    pairs = _parse_cookie_header(cookie_header)
    if not pairs:
        return False
    try:
        ws_url = ""
        async with httpx.AsyncClient(timeout=1.5) as client:
            for _ in range(6):
                try:
                    pages = (await client.get(f"http://127.0.0.1:{cdp_port}/json/list")).json()
                    page = next((p for p in pages if isinstance(p, dict) and p.get("type") == "page"
                                 and p.get("webSocketDebuggerUrl")), None)
                    if page is not None:
                        ws_url = str(page["webSocketDebuggerUrl"])
                        break
                except Exception:  # noqa: BLE001
                    pass
                await asyncio.sleep(0.3)
        if not ws_url:
            return False
        cookies = [
            {"name": name, "value": value, "url": url, "secure": True}
            for url in ("https://muse.ai", "https://agent.meta.ai")
            for name, value in pairs
        ]
        await _cdp_send(ws_url, "Network.setCookies", {"cookies": cookies})
        if target_url:
            await _cdp_send(ws_url, "Page.navigate", {"url": target_url})
        return True
    except Exception as error:  # noqa: BLE001
        logger.warning("CDP Muse cookie injection failed for port %s: %s", cdp_port, type(error).__name__)
        return False


async def fetch_cdp_muse_cookies(cdp_port: int) -> str | None:
    """Read HttpOnly muse.ai cookies from a running Chromium CDP endpoint."""
    async with httpx.AsyncClient(timeout=3.0) as client:
        try:
            ver = (await client.get(f"http://127.0.0.1:{cdp_port}/json/version")).json()
            ws_url = ver.get("webSocketDebuggerUrl")
            if ws_url:
                cookies = await _cdp_call(ws_url, "Storage.getCookies")
                header = _extract_muse_cookie_header(cookies)
                if header:
                    return header
        except Exception:  # noqa: BLE001
            pass
        try:
            pages = (await client.get(f"http://127.0.0.1:{cdp_port}/json/list")).json()
            for page in pages if isinstance(pages, list) else []:
                ws_url = page.get("webSocketDebuggerUrl")
                if ws_url:
                    cookies = await _cdp_call(ws_url, "Network.getAllCookies")
                    header = _extract_muse_cookie_header(cookies)
                    if header:
                        return header
        except Exception:  # noqa: BLE001
            pass
    return None


async def save_captured_cookies(agent_id: int, cookie_header: str, step_label: str = "云端登录成功") -> bool:
    """Validate captured cookies against Meta Muse, persist encrypted and broadcast."""
    with SessionLocal() as db:
        agent = db.get(Agent, agent_id)
        if agent is None or agent.transport != "muse_direct":
            return False
        encrypted = encrypt_secret(cookie_header)
        probe = SimpleNamespace(muse_cookie_enc=encrypted, muse_proxy_url=agent.muse_proxy_url)
    try:
        await asyncio.to_thread(muse_direct_client.validate_credentials, probe)
    except Exception as exc:  # noqa: BLE001
        logger.debug("Credential probe not ready for agent %s (%s)", agent_id, type(exc).__name__)
        return False
    with SessionLocal() as db:
        agent = db.get(Agent, agent_id)
        if agent is None:
            return False
        agent.muse_cookie_enc = encrypted
        agent.status = "idle"
        agent.current_step = step_label
        db.commit()
        db.refresh(agent)
        await bridge_service.broadcast_agent_status(db, agent)
    return True


async def _headless_refresh_impl(agent_id: int, timeout: float = 25.0) -> bool:
    """Silently refresh a muse_direct account's cookies using its saved Chromium profile."""
    binary = find_chromium_binary()
    if not binary or not has_profile(agent_id):
        return False
    with SessionLocal() as db:
        agent = db.get(Agent, agent_id)
        if agent is None or agent.transport != "muse_direct":
            return False
        proxy, proxy_auth = split_proxy_credentials(
            agent.muse_proxy_url or notification_service.get_default_proxy() or settings.muse_default_proxy or ""
        )
    cdp_port = pick_free_port(9250, 9290)
    args = [
        binary, "--headless=new", f"--user-data-dir={profile_dir(agent_id)}",
        f"--remote-debugging-port={cdp_port}", "--remote-debugging-address=127.0.0.1",
        "--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu", "--no-first-run",
    ]
    if proxy:
        args.append(f"--proxy-server={proxy}")
    args.append("https://muse.ai/")
    proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    auth_task = None
    if proxy_auth:
        auth_task = await start_cdp_proxy_auth(cdp_port, proxy_auth[0], proxy_auth[1])
        await navigate_cdp_page(cdp_port, "https://muse.ai/")
    try:
        deadline = asyncio.get_running_loop().time() + timeout
        while asyncio.get_running_loop().time() < deadline:
            cookie = await fetch_cdp_muse_cookies(cdp_port)
            if cookie and await save_captured_cookies(agent_id, cookie, "云端自动续期成功"):
                return True
            await asyncio.sleep(2.0)
        return False
    finally:
        if auth_task and not auth_task.done():
            auth_task.cancel()
        proc.terminate()
        await asyncio.to_thread(proc.wait, 5)


async def _guarded_impl(agent_id: int, timeout: float) -> tuple[bool, str]:
    # 拿到锁后复检 profile（排队期间可能被重置）与交互会话
    if not has_profile(agent_id):
        return False, "no_profile"
    from app.services import cloud_login_service

    session_status = cloud_login_service.get_status(agent_id)
    if session_status.get("active") or session_status.get("status") in ("starting", "waiting_login"):
        return False, "interactive_session_active"
    ok = await _headless_refresh_impl(agent_id, timeout=timeout)
    return (True, "ok") if ok else (False, "failed")


async def try_headless_refresh(
    agent_id: int, timeout: float = 25.0, *, wait_lock: bool = False
) -> tuple[bool, str]:
    """Run headless_refresh under the global Chromium mutex.

    Non-blocking callers get (False, "busy") immediately when lock is held so
    background triggers never queue a pile of Chromium launches.
    """
    if _HEADLESS_REFRESH_LOCK.locked() and not wait_lock:
        return False, "busy"

    if not find_chromium_binary():
        return False, "no_binary"
    if not has_profile(agent_id):
        return False, "no_profile"

    from app.services import cloud_login_service

    session_status = cloud_login_service.get_status(agent_id)
    if session_status.get("active") or session_status.get("status") in ("starting", "waiting_login"):
        return False, "interactive_session_active"

    async with _HEADLESS_REFRESH_LOCK:
        return await _guarded_impl(agent_id, timeout)


async def headless_refresh(
    agent_id: int, timeout: float = 25.0, *, wait_lock: bool = False
) -> bool:
    """Silently refresh cookies (kept signature-compatible; serialized globally)."""
    ok, _reason = await try_headless_refresh(agent_id, timeout=timeout, wait_lock=wait_lock)
    return ok
