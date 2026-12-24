"""Tests for WO-20261224-03: profile stale lock cleanup, cross-process flock and interactive priority."""

import asyncio
import fcntl
import json
import os
import select
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest

from app.core.config import settings
from app.core.db import SessionLocal
from app.core.exceptions import ConflictError
from app.core.security import encrypt_secret
from app.models import Agent
from app.services import cloud_login_cdp, cloud_login_service, notification_service
from app.services.muse_direct_runtime import refresh as refresh_mod

REAL_POPEN = subprocess.Popen


class _FakeProc:
    instances = []
    live = 0
    max_live = 0

    def __init__(self, args, **kwargs):
        self.args = args
        self.terminated = False
        self.killed = False
        self.waited = False
        _FakeProc.instances.append(self)
        _FakeProc.live += 1
        _FakeProc.max_live = max(_FakeProc.max_live, _FakeProc.live)

    def terminate(self):
        if not self.terminated:
            self.terminated = True
            _FakeProc.live -= 1

    def kill(self):
        self.killed = True
        self.terminate()

    def wait(self, timeout=None):
        self.waited = True
        return 0


@pytest.fixture(autouse=True)
def isolated_profile_env(monkeypatch, tmp_path):
    root = tmp_path / "profiles"
    monkeypatch.setattr(cloud_login_cdp, "profile_dir", lambda aid: root / f"agent-{aid}")
    monkeypatch.setattr(cloud_login_cdp, "find_chromium_binary", lambda: "/fake/chromium")
    monkeypatch.setattr(
        cloud_login_service, "get_status", lambda _aid: {"active": False, "status": "idle"}
    )
    monkeypatch.setattr(cloud_login_cdp, "_HEADLESS_REFRESH_LOCK", asyncio.Lock())
    monkeypatch.setattr(settings, "muse_cookie_auto_refresh_enabled", True)
    monkeypatch.setattr(settings, "muse_cookie_refresh_backoff_seconds", "120,300,900,1800")
    monkeypatch.setattr(settings, "muse_cookie_refresh_headless_timeout_seconds", 25.0)
    monkeypatch.setattr(settings, "muse_default_proxy", "")
    monkeypatch.setattr(notification_service, "get_default_proxy", lambda: "")
    _FakeProc.instances = []
    _FakeProc.live = 0
    _FakeProc.max_live = 0

    def fake_popen(args, *a, **k):
        cmd = args[0] if isinstance(args, (list, tuple)) and args else args
        if "chrom" in str(cmd).lower():
            return _FakeProc(args, **k)
        return REAL_POPEN(args, *a, **k)

    monkeypatch.setattr(subprocess, "Popen", fake_popen)


@pytest.fixture()
def cookie_agent(client):
    handle = f"lock-{uuid.uuid4().hex[:8]}"
    with SessionLocal() as db:
        row = Agent(
            handle=handle,
            display_name=handle,
            token_hash=uuid.uuid4().hex + uuid.uuid4().hex,
            transport="muse_direct",
            muse_cookie_enc=encrypt_secret("hatch_sess=test-only"),
            status="auth_expired",
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        aid = row.id
    pdir = cloud_login_cdp.profile_dir(aid)
    pdir.mkdir(parents=True, exist_ok=True)
    (pdir / "Default").mkdir(exist_ok=True)
    (pdir / "Default" / "Cookies").write_bytes(b"fake-cookie-db")
    return aid


def _get_agent(aid: int) -> Agent:
    with SessionLocal() as db:
        agent = db.get(Agent, aid)
        db.expunge(agent)
        return agent


def _make_singleton(pdir: Path, target: str, with_sidecars: bool = True) -> Path:
    lock = pdir / "SingletonLock"
    if os.path.lexists(lock):
        lock.unlink()
    lock.symlink_to(target)
    if with_sidecars:
        (pdir / "SingletonSocket").symlink_to("/tmp/nonexistent-old-sock/SingletonSocket")
        (pdir / "SingletonCookie").symlink_to("old-cookie-value")
    return lock


# ---------------------------------------------------------------------------
# 1. Stale lock detection & cleanup
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("target_kind", ["old_host", "dead_pid_host", "dead_pid_plain"])
def test_stale_singleton_lock_cleaned_and_headless_runs(
    cookie_agent, monkeypatch, target_kind
):
    pdir = cloud_login_cdp.profile_dir(cookie_agent)
    if target_kind == "old_host":
        # 即便旧主机名的 PID 在当前容器恰好存在（当前进程 PID），主机名不符也判为旧容器残锁
        target = f"a1f3fa73d08b-{os.getpid()}"
    elif target_kind == "dead_pid_host":
        target = f"{socket.gethostname()}-99999999"
    else:
        target = "99999999"
    lock = _make_singleton(pdir, target)

    async def fake_fetch(port):
        return "hatch_sess=fresh-fake"

    async def fake_save(aid, cookie, label=""):
        return True

    monkeypatch.setattr(cloud_login_cdp, "fetch_cdp_muse_cookies", fake_fetch)
    monkeypatch.setattr(cloud_login_cdp, "save_captured_cookies", fake_save)

    ok, reason = asyncio.run(cloud_login_cdp.try_headless_refresh(cookie_agent, timeout=2))
    assert (ok, reason) == (True, "ok")
    assert not os.path.lexists(lock)
    assert not (pdir / "SingletonSocket").is_symlink()
    assert not (pdir / "SingletonCookie").is_symlink()
    assert len(_FakeProc.instances) == 1
    assert _FakeProc.instances[0].terminated is True
    assert _FakeProc.instances[0].waited is True
    # 完成后 flock 也已释放，可立即再次获取
    fd = cloud_login_cdp._acquire_profile_flock(pdir)
    assert fd is not None
    cloud_login_cdp._release_profile_flock(fd)


def test_singleton_lock_parse_and_state(tmp_path):
    assert cloud_login_cdp.parse_singleton_lock_target("my-host-name-1234") == ("my-host-name", 1234)
    assert cloud_login_cdp.parse_singleton_lock_target("5678") == (None, 5678)
    assert cloud_login_cdp.parse_singleton_lock_target("garbage") == (None, None)
    assert cloud_login_cdp.singleton_lock_state(tmp_path) == "absent"


@pytest.mark.parametrize("prefix", ["./", "../", "/abs/path/", "nested/dir/"])
def test_symlink_target_with_path_prefix_live_pid_not_deleted(tmp_path, prefix):
    host = socket.gethostname()
    pid = os.getpid()
    assert cloud_login_cdp.parse_singleton_lock_target(f"{prefix}{host}-{pid}") == (host, pid)
    lock = _make_singleton(tmp_path, f"{prefix}{host}-{pid}")
    assert cloud_login_cdp.singleton_lock_state(tmp_path) == "active"
    assert cloud_login_cdp.clear_stale_singleton_locks(tmp_path) is False
    assert os.path.lexists(lock)


@pytest.mark.parametrize("target_kind", ["superscript_host", "superscript_plain", "fullwidth_host", "garbage", "host_letters", "zero_pid"])
def test_unparseable_unicode_or_garbage_lock_target_never_raises_or_deletes(
    cookie_agent, tmp_path, target_kind
):
    host = socket.gethostname()
    targets = {
        "superscript_host": f"{host}-²",
        "superscript_plain": "²",
        "fullwidth_host": f"{host}-１２３",
        "garbage": "not-a-pid-garbage",
        "host_letters": f"{host}-abc",
        "zero_pid": f"{host}-0",
    }
    parsed_pid = cloud_login_cdp.parse_singleton_lock_target(targets[target_kind])[1]
    assert parsed_pid is None or parsed_pid <= 0
    # 独立 tmp_path 下构造锁文件验证 state / clear_stale
    lock_dir = tmp_path / target_kind
    lock_dir.mkdir()
    lock = _make_singleton(lock_dir, targets[target_kind])
    assert cloud_login_cdp.singleton_lock_state(lock_dir) == "active"
    assert cloud_login_cdp.clear_stale_singleton_locks(lock_dir) is False
    assert os.path.lexists(lock)

    # 经续期入口走完整调用链：不抛 ValueError 中断本轮循环，返回 busy 且保留锁
    pdir = cloud_login_cdp.profile_dir(cookie_agent)
    pdir.mkdir(parents=True, exist_ok=True)
    agent_lock = _make_singleton(pdir, targets[target_kind])
    ok, reason = asyncio.run(cloud_login_cdp.try_headless_refresh(cookie_agent, timeout=2))
    assert (ok, reason) == (False, "busy")
    assert os.path.lexists(agent_lock)
    assert _FakeProc.instances == []


# ---------------------------------------------------------------------------
# 2. Active local process lock: busy, never force-delete, no fail_count/backoff
# ---------------------------------------------------------------------------

def test_active_local_singleton_lock_skips_busy_without_fail_count(cookie_agent, monkeypatch):
    pdir = cloud_login_cdp.profile_dir(cookie_agent)
    # 本容器活进程（pytest 自身 PID）持有的锁绝不能被删
    lock = _make_singleton(pdir, f"{socket.gethostname()}-{os.getpid()}")
    before_json = json.dumps({"fail_count": 2, "next_attempt_at": time.time() - 10})
    with SessionLocal() as db:
        db.get(Agent, cookie_agent).cookie_refresh_json = before_json
        db.commit()

    ok, reason = asyncio.run(cloud_login_cdp.try_headless_refresh(cookie_agent, timeout=2))
    assert ok is False and reason == "busy"
    assert os.path.lexists(lock)
    assert _FakeProc.instances == []

    # 调度层遇到 busy 不增加 fail_count、不推进 next_attempt_at，下个周期照常重试
    assert asyncio.run(refresh_mod.attempt_cookie_refresh(cookie_agent, source="scheduler")) is False
    st = json.loads(_get_agent(cookie_agent).cookie_refresh_json)
    assert st["fail_count"] == 2
    assert st["next_attempt_at"] < time.time()


# ---------------------------------------------------------------------------
# 3. Cross-process flock mutual exclusion (real child process holding flock)
# ---------------------------------------------------------------------------

def test_cross_process_flock_blocks_headless_until_released(cookie_agent, monkeypatch):
    pdir = cloud_login_cdp.profile_dir(cookie_agent)
    lock_path = pdir / cloud_login_cdp.PROFILE_FLOCK_NAME
    script = (
        "import fcntl, sys, time\n"
        "fd = open(sys.argv[1], 'w')\n"
        "fcntl.flock(fd, fcntl.LOCK_EX)\n"
        "print('LOCKED', flush=True)\n"
        "sys.stdin.readline()\n"
        "fcntl.flock(fd, fcntl.LOCK_UN)\n"
    )
    child = REAL_POPEN(
        [sys.executable, "-c", script, str(lock_path)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
    )
    try:
        ready, _, _ = select.select([child.stdout], [], [], 5.0)
        assert ready and child.stdout.readline().strip() == "LOCKED"

        async def fake_fetch(port):
            return "hatch_sess=should-not-reach"

        monkeypatch.setattr(cloud_login_cdp, "fetch_cdp_muse_cookies", fake_fetch)
        ok, reason = asyncio.run(cloud_login_cdp.try_headless_refresh(cookie_agent, timeout=2))
        assert (ok, reason) == (False, "busy")
        assert _FakeProc.instances == []

        # 子进程释放锁后立即可正常续期
        child.stdin.write("release\n")
        child.stdin.flush()
        assert child.wait(timeout=5) == 0

        async def ok_fetch(port):
            return "hatch_sess=fresh-fake"

        async def fake_save(aid, cookie, label=""):
            return True

        monkeypatch.setattr(cloud_login_cdp, "fetch_cdp_muse_cookies", ok_fetch)
        monkeypatch.setattr(cloud_login_cdp, "save_captured_cookies", fake_save)
        assert asyncio.run(cloud_login_cdp.try_headless_refresh(cookie_agent, timeout=2)) == (True, "ok")
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=5)


def test_concurrent_tasks_process_local_lock_precheck_max_one_chromium(cookie_agent, monkeypatch):
    async def fake_fetch(port):
        await asyncio.sleep(0.05)
        return "hatch_sess=fresh-fake"

    async def fake_save(aid, cookie, label=""):
        return True

    monkeypatch.setattr(cloud_login_cdp, "fetch_cdp_muse_cookies", fake_fetch)
    monkeypatch.setattr(cloud_login_cdp, "save_captured_cookies", fake_save)

    async def main():
        # 分别针对不同 agent profile 并发发起：由进程内全局 asyncio.Lock 预检拦下（跨进程 flock 见上条子进程用例）
        aid2 = cookie_agent + 100000
        p2 = cloud_login_cdp.profile_dir(aid2)
        p2.mkdir(parents=True, exist_ok=True)
        return await asyncio.gather(
            cloud_login_cdp.try_headless_refresh(cookie_agent, timeout=2),
            cloud_login_cdp.try_headless_refresh(aid2, timeout=2),
        )

    results = asyncio.run(main())
    assert sorted(r[0] for r in results) == [False, True]
    assert (False, "busy") in results
    assert _FakeProc.max_live == 1


# ---------------------------------------------------------------------------
# 4. Interactive login priority & automatic resumption on next scan
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("status_dict,expected_reason", [
    ({"active": True, "status": "starting"}, "interactive_session_active"),
    ({"active": True, "status": "waiting_login"}, "interactive_session_active"),
    ({"active": False, "status": "waiting_login"}, "interactive_session_active"),
])
def test_interactive_session_active_skips_and_resumes_next_cycle(
    cookie_agent, monkeypatch, status_dict, expected_reason
):
    state = {"status": dict(status_dict)}
    monkeypatch.setattr(cloud_login_service, "get_status", lambda _aid: state["status"])
    with SessionLocal() as db:
        db.get(Agent, cookie_agent).cookie_refresh_json = json.dumps({
            "fail_count": 1, "next_attempt_at": time.time() - 1,
        })
        db.commit()

    async def fake_fetch(port):
        return "hatch_sess=fresh-fake"

    async def fake_save(aid, cookie, label=""):
        return True

    monkeypatch.setattr(cloud_login_cdp, "fetch_cdp_muse_cookies", fake_fetch)
    monkeypatch.setattr(cloud_login_cdp, "save_captured_cookies", fake_save)

    # 活跃期间调度扫描跳过，不计失败、不改 status（DB 为 session 级，可能有其它用例的过期账号）
    assert asyncio.run(refresh_mod.sync_cookie_refreshes_once()) >= 1
    st = json.loads(_get_agent(cookie_agent).cookie_refresh_json)
    assert st["fail_count"] == 1
    assert _get_agent(cookie_agent).status == "auth_expired"
    assert _FakeProc.instances == []

    # 交互登录结束后，无需重启或人工干预，下一个 30s 扫描周期自动恢复续期并回到 idle
    state["status"] = {"active": False, "status": "captured"}
    assert asyncio.run(refresh_mod.sync_cookie_refreshes_once()) >= 1
    after = _get_agent(cookie_agent)
    st2 = json.loads(after.cookie_refresh_json)
    assert after.status == "idle"
    assert st2["fail_count"] == 0
    assert st2["last_error"] is None
    assert len(_FakeProc.instances) == 1 and _FakeProc.instances[0].terminated


def test_headless_skips_when_interactive_holds_active_singleton(cookie_agent, monkeypatch):
    # get_status 尚未更新但 OS 层 SingletonLock 显示本机活浏览器（跨 worker / 重启后）
    pdir = cloud_login_cdp.profile_dir(cookie_agent)
    lock = _make_singleton(pdir, f"{socket.gethostname()}-{os.getpid()}")
    assert asyncio.run(cloud_login_cdp.try_headless_refresh(cookie_agent, timeout=2)) == (False, "busy")
    assert os.path.lexists(lock)


# ---------------------------------------------------------------------------
# 5. Interactive _spawn_browser_stack stale-lock cleanup
# ---------------------------------------------------------------------------

def test_spawn_browser_stack_cleans_stale_lock(monkeypatch, tmp_path):
    aid = 424242
    pdir = tmp_path / f"agent-{aid}"
    pdir.mkdir(parents=True)
    lock = _make_singleton(pdir, f"a1f3fa73d08b-{os.getpid()}")
    monkeypatch.setattr(cloud_login_cdp, "profile_dir", lambda _aid: pdir)
    monkeypatch.setattr(cloud_login_service, "profile_dir", lambda _aid: pdir)
    monkeypatch.setattr(cloud_login_service, "find_chromium_binary", lambda: "/fake/chromium")
    monkeypatch.setattr(
        cloud_login_service.shutil, "which",
        lambda name: f"/fake/{name}" if name in ("Xvfb", "x11vnc", "openbox") else None,
    )
    monkeypatch.setattr(cloud_login_service.time, "sleep", lambda _s: None)
    monkeypatch.setattr(subprocess, "Popen", _FakeProc)

    procs = cloud_login_service._spawn_browser_stack(90, 5910, 9222, aid, "")
    assert len(procs) == 4  # xvfb + openbox + x11vnc + chromium
    assert not os.path.lexists(lock)
    assert not (pdir / "SingletonSocket").is_symlink()
    chrome_procs = [p for p in procs if "chrom" in str(p.args[0]).lower()]
    assert len(chrome_procs) == 1 and chrome_procs[0].terminated is False


def test_spawn_browser_stack_refuses_active_lock_without_killing_profile(monkeypatch, tmp_path):
    aid = 424243
    pdir = tmp_path / f"agent-{aid}"
    pdir.mkdir(parents=True)
    lock = _make_singleton(pdir, f"{socket.gethostname()}-{os.getpid()}")
    monkeypatch.setattr(cloud_login_service, "profile_dir", lambda _aid: pdir)
    monkeypatch.setattr(cloud_login_service, "find_chromium_binary", lambda: "/fake/chromium")
    monkeypatch.setattr(
        cloud_login_service.shutil, "which",
        lambda name: f"/fake/{name}" if name in ("Xvfb", "x11vnc") else None,
    )

    with pytest.raises(ConflictError):
        cloud_login_service._spawn_browser_stack(91, 5911, 9223, aid, "")
    assert os.path.lexists(lock)
    assert _FakeProc.instances == []


# ---------------------------------------------------------------------------
# 6. Process cleanup & backoff/persistence regression + auto-refresh kept enabled
# ---------------------------------------------------------------------------

def test_auto_refresh_defaults_preserved():
    from app.core.config import Settings

    defaults = Settings.model_fields
    assert defaults["muse_cookie_auto_refresh_enabled"].default is True
    assert defaults["muse_cookie_refresh_scan_interval_seconds"].default == 30.0
    assert defaults["muse_cookie_refresh_backoff_seconds"].default == "120,300,900,1800"
    assert refresh_mod.DEFAULT_BACKOFF_SCHEDULE == (120.0, 300.0, 900.0, 1800.0)


def test_failure_terminates_process_releases_flock_and_keeps_backoff(cookie_agent, monkeypatch):
    # 失败时 fail_count +1、退避 120s、进程被 terminate/wait、flock 被释放
    async def none_fetch(port):
        return None

    orig_sleep = asyncio.sleep

    async def fast_sleep(_s):
        await orig_sleep(0.001)

    monkeypatch.setattr(cloud_login_cdp, "fetch_cdp_muse_cookies", none_fetch)
    monkeypatch.setattr(cloud_login_cdp.asyncio, "sleep", fast_sleep)
    monkeypatch.setattr(settings, "muse_cookie_refresh_headless_timeout_seconds", 0.05)

    with SessionLocal() as db:
        db.get(Agent, cookie_agent).cookie_refresh_json = "{}"
        db.commit()

    assert asyncio.run(refresh_mod.attempt_cookie_refresh(cookie_agent, source="scheduler", now=1000.0)) is False
    st = json.loads(_get_agent(cookie_agent).cookie_refresh_json)
    assert st["fail_count"] == 1
    assert st["next_attempt_at"] == 1120.0
    assert st["last_error_kind"] == "headless_failed"
    assert len(_FakeProc.instances) == 1
    assert _FakeProc.instances[0].terminated and _FakeProc.instances[0].waited

    # flock 未泄漏：立即可以从外部子进程/当前进程重新非阻塞拿到
    fd = cloud_login_cdp._acquire_profile_flock(cloud_login_cdp.profile_dir(cookie_agent))
    assert fd is not None
    cloud_login_cdp._release_profile_flock(fd)


def test_proxy_auth_setup_exception_still_terminates_proc_and_releases_flock(cookie_agent, monkeypatch):
    with SessionLocal() as db:
        db.get(Agent, cookie_agent).muse_proxy_url = "http://user:pass@127.0.0.1:7890"
        db.commit()

    async def boom(*_a, **_k):
        raise RuntimeError("proxy auth failed")

    monkeypatch.setattr(cloud_login_cdp, "start_cdp_proxy_auth", boom)

    with pytest.raises(RuntimeError):
        asyncio.run(cloud_login_cdp.try_headless_refresh(cookie_agent, timeout=2))
    assert len(_FakeProc.instances) == 1
    assert _FakeProc.instances[0].terminated and _FakeProc.instances[0].waited
    fd = cloud_login_cdp._acquire_profile_flock(cloud_login_cdp.profile_dir(cookie_agent))
    assert fd is not None
    cloud_login_cdp._release_profile_flock(fd)
