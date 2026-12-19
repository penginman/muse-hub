"""CDP cookie extraction, validation and headless refresh for cloud Muse login."""

import asyncio
import json
import logging
import shutil
import socket
import subprocess
from pathlib import Path
from types import SimpleNamespace

import httpx
import websockets

from app.core.config import BACKEND_DIR, settings
from app.core.db import SessionLocal
from app.core.security import encrypt_secret
from app.models import Agent
from app.services import bridge_service, muse_direct_client, notification_service

logger = logging.getLogger("muse.cloud_login")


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


async def headless_refresh(agent_id: int, timeout: float = 25.0) -> bool:
    """Silently refresh a muse_direct account's cookies using its saved Chromium profile."""
    binary = find_chromium_binary()
    if not binary or not has_profile(agent_id):
        return False
    with SessionLocal() as db:
        agent = db.get(Agent, agent_id)
        if agent is None or agent.transport != "muse_direct":
            return False
        proxy = (
            agent.muse_proxy_url or notification_service.get_default_proxy() or settings.muse_default_proxy or ""
        ).strip()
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
    try:
        deadline = asyncio.get_running_loop().time() + timeout
        while asyncio.get_running_loop().time() < deadline:
            cookie = await fetch_cdp_muse_cookies(cdp_port)
            if cookie and await save_captured_cookies(agent_id, cookie, "云端自动续期成功"):
                return True
            await asyncio.sleep(2.0)
        return False
    finally:
        proc.terminate()
        await asyncio.to_thread(proc.wait, 5)
