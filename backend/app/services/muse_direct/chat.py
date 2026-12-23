"""Chat streaming, rich replies and progress translation for Meta Muse."""

import inspect
import json
import logging
import os
import queue
import re
import threading
import time
from typing import Any, Callable

from app.services.muse_direct.cancellation import _active_cancel_event, _begin_cancel_event, _clear_cancel_event
from app.services.muse_direct.constants import _HATCH_MARKER_RE, PROGRESS_THROTTLE_SECONDS, SILENT_NOTICE_INTERVAL_SECONDS, SILENT_PROGRESS_SECONDS, SILENT_STALL_SECONDS
from app.core.config import settings
from app.services.muse_direct.errors import (
    MuseAuthError,
    MuseCancelledError,
    MuseChallengeError,
    MuseDirectError,
    MuseRateLimitError,
    MuseTimeoutError,
)
from app.services.muse_direct.transport import _session

_MEDIA_FOLLOWUP_RE = re.compile(
    r"(?:media-generation-[\w.-]+|your_files/[\w./-]+)\.(?:mp4|webm|mov|png|jpg|jpeg|webp|gif|pdf)"
)
_MEDIA_EVENT_KEYS = ("media", "video", "image", "presentation", "generate")

logger = logging.getLogger("muse.marker_diag")
_TICKET_MARKER_HINTS = ("【任务单】", "【任务完成", "【任务审查", "任务单开始", "任务完成开始", "任务审查开始")


def _log_marker_diagnostic(event: dict, converted_text: str) -> None:
    """Log whether ticket markers survive muse-cli bridge conversion."""
    try:
        raw = json.dumps(event, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        raw = str(event)
    raw_has = any(hint in raw for hint in _TICKET_MARKER_HINTS)
    converted_has = any(hint in (converted_text or "") for hint in _TICKET_MARKER_HINTS)
    if raw_has or converted_has:
        logger.info(
            "ticket marker diagnostic: raw_event_has_marker=%s converted_has_marker=%s",
            raw_has, converted_has)


def _node_id() -> str:
    """Resolve the Meta Muse node id from env or muse-cli config."""
    value = os.environ.get("MUSE_NODE_ID", "").strip()
    if value:
        return value
    try:
        from muse_cli.cli import load_config

        value = str(load_config().get("node_id") or "")
    except Exception as error:  # noqa: BLE001
        raise MuseDirectError("无法读取 muse-cli node_id") from error
    if not value:
        raise MuseDirectError("muse-cli 配置缺少 node_id")
    return value

def _is_commentary(event: dict) -> bool:
    """Detect Meta Muse pre-tool commentary messages that precede the real final reply."""
    payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
    meta = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
    return bool(
        meta.get("public_commentary")
        or str(meta.get("message_kind") or "").lower() == "commentary"
        or str(meta.get("recipient") or "").lower() == "commentary"
    )

def _is_reply(event: dict, baseline: int) -> bool:
    """Prefer muse-cli's reply discriminator, never treating pre-tool commentary as final."""
    if _is_commentary(event):
        return False
    try:
        from muse_cli.cli import is_reply

        return bool(is_reply(event, baseline))
    except ImportError:
        payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
        return (
            event.get("event_name") == "message.assistant"
            and int(event.get("seq") or 0) > baseline
            and bool(payload.get("status"))
            and bool(payload.get("display_text") or payload.get("content"))
        )

def _send_once(agent, params: dict, scope: dict, timeout: float, use_pool: bool) -> str:
    """Send one message over a warm or fresh Gateway and poll rapidly for reply."""
    with _session(agent, slot="chat", use_pool=use_pool) as gateway:
        history = gateway.call_json("chat.history", body={"limit": 1, **scope}, timeout=15)
        baseline = max((int(event.get("seq") or 0) for event in history.get("chat_events", [])), default=0)
        gateway._open("chat.stream", body=params)  # noqa: SLF001 - muse-cli public workflow
        deadline = time.time() + max(1.0, timeout)
        while time.time() < deadline:
            try:
                history = gateway.call_json("chat.history", body={"limit": 10, **scope}, timeout=15)
            except (TimeoutError, OSError):
                time.sleep(0.5)
                continue
            events = sorted(history.get("chat_events", []), key=lambda event: event.get("seq", 0))
            for event in events:
                if _is_reply(event, baseline):
                    payload = event.get("payload") or {}
                    return str(payload.get("display_text") or payload.get("content") or "").strip()
            time.sleep(0.35)
    raise MuseTimeoutError("等待 Meta Muse 回复超时")

class RichReply(str):
    """Backward-compatible string reply that also carries rich metadata."""

    def __new__(cls, text: str, rich: dict):
        instance = str.__new__(cls, text)
        instance.rich = rich
        return instance

def send_message(agent, text: str, session_id: str | None = None, timeout: float | None = None,
                 on_progress: Callable[[str], None] | None = None,
                 cancel_event=None) -> str:
    """Send through the rich path while preserving the legacy string return."""
    rich = send_message_rich(agent, text, session_id=session_id, timeout=timeout,
                             on_progress=on_progress, cancel_event=cancel_event)
    return RichReply(str(rich.get("text") or ""), rich)

def list_chat_events(agent, session_id: str | None = None, limit: int = 30) -> list[dict]:
    """Read recent chat history events on the warm approval slot."""
    scope = {"session_id": session_id} if session_id else {}
    with _session(agent, slot="approval") as gateway:
        history = gateway.call_json("chat.history", body={"limit": limit, **scope}, timeout=15)
    events = history.get("chat_events", []) if isinstance(history, dict) else []
    return [event for event in events if isinstance(event, dict)]

def rich_message(event: dict) -> dict | None:
    """Public wrapper around muse-cli bridge.to_message."""
    return _event_to_rich(event)

def create_session(agent, title: str = "Muse Hub") -> str:
    """Create an isolated Meta chat session for side-thread work."""
    from muse_cli import cli as muse_cli
    with _session(agent, slot="chat") as gateway:
        data = muse_cli.start_session(gateway, title)
    return str(data.get("session_id") or data.get("id") or "")

def list_meta_sessions(agent, limit: int = 25) -> list[dict]:
    """List writable official Meta Muse sessions so users can attach an existing thread."""
    with _session(agent, slot="approval") as gateway:
        raw = gateway.call_json("sessions.list", body={}, timeout=15)
    rows = raw.get("sessions") if isinstance(raw, dict) else []
    items: list[dict] = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or not row.get("session_id"):
            continue
        if row.get("can_send_messages") is False or row.get("archived"):
            continue
        items.append({
            "session_id": str(row["session_id"]),
            "title": str(row.get("title") or ("主会话" if row.get("is_primary") else "未命名旁聊"))[:80],
            "snippet": str(row.get("snippet") or "").strip()[:100],
            "is_primary": bool(row.get("is_primary")),
            "updated_at_ms": int(row.get("updated_at_ms") or 0),
        })
    items.sort(key=lambda s: (s["is_primary"], s["updated_at_ms"]), reverse=True)
    return items[:limit]

def _clean_muse_text(raw: str) -> str:
    """Strip Meta internal [[hatch_widget:...]] markers from assistant text."""
    return _HATCH_MARKER_RE.sub("", raw or "").strip()

def _event_to_rich(event: dict) -> dict | None:
    """Map one event through muse-cli bridge, stripping widget placeholders."""
    try:
        from muse_cli.bridge import to_message
    except ImportError:
        payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
        text = _clean_muse_text(str(payload.get("display_text") or payload.get("content") or ""))
        _log_marker_diagnostic(event, text)
        native = str(payload.get("message_id") or "")
        return {"text": text, "native_message_id": native, "choices": [], "files": [], "seq": int(event.get("seq") or 0)} if text else None
    row = to_message(event)
    if not row:
        _log_marker_diagnostic(event, "")
        return None
    _log_marker_diagnostic(event, str(row.get("text") or ""))
    return {
        "text": _clean_muse_text(str(row.get("text") or "")),
        "native_message_id": str(row.get("id") or "").strip(),
        "choices": row.get("choices") if isinstance(row.get("choices"), list) else [],
        "files": row.get("files") if isinstance(row.get("files"), list) else [],
        "card": row.get("card"),
        "push": bool(row.get("push")),
        "final": bool(row.get("final")),
        "seq": int(row.get("seq") or 0),
    }

def _draft_snapshot(event: dict) -> str | None:
    """Return the visible tail of one non-final assistant draft, if any.

    Muse streams its answer into ``chat.history`` as a growing message event
    before the final one lands. Surfacing that tail turns a silent wait into a
    live typewriter, instead of leaving the user staring at a spinner.
    """
    if _is_commentary(event):
        return None
    rich = _event_to_rich(event)
    if not rich or rich.get("final"):
        return None
    text = str(rich.get("text") or "").strip()
    return text[-240:] if text else None


def _find_payload_value(payload: Any, keys: tuple[str, ...], depth: int = 3) -> str | None:
    """Find the first non-empty scalar for keys inside nested event payloads."""
    if depth < 0 or not isinstance(payload, (dict, list)):
        return None
    if isinstance(payload, list):
        for item in payload:
            found = _find_payload_value(item, keys, depth - 1)
            if found:
                return found
        return None
    for key in keys:
        value = payload.get(key)
        if isinstance(value, (str, int, float)) and str(value).strip():
            return str(value).strip()
    for value in payload.values():
        found = _find_payload_value(value, keys, depth - 1)
        if found:
            return found
    return None

def _domain_label(raw: str) -> str:
    """Reduce a URL to a short host label for a progress line."""
    text = str(raw or "").strip()
    if "://" in text:
        text = text.split("://", 1)[1]
    text = text.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
    return text[:80] or "网页"

def _action_label(raw: str) -> str:
    """Translate common browser actions while preserving unknown labels."""
    text = str(raw or "").strip()
    labels = {"click": "点击", "left_click": "点击", "type": "输入", "input": "输入",
              "navigate": "打开网页", "open": "打开网页", "screenshot": "截图"}
    return labels.get(text.lower(), text)[:60]

def _progress_text(event: dict) -> str | None:
    """Translate one Meta execution event into a short Chinese progress line."""
    payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
    if _is_media_generation_event(event):
        return "正在生成图片/视频中..."
    if _is_commentary(event):
        comment = _clean_muse_text(str(payload.get("display_text") or payload.get("content") or ""))
        return comment[:80] if comment else None
    name = str(event.get("event_name") or "").lower()
    tool_event = any(key in name for key in ("tool.call", "tool.start"))
    browser_event = any(key in name for key in (
        "browser", "computer", "action", "navigate", "click", "screenshot", "presentation"))
    if not (tool_event or browser_event or "delta.status" in name or "thinking" in name):
        return None
    if "screenshot" in name or "presentation" in name:
        return "正在生成截图或文件..."
    url = _find_payload_value(payload, ("url", "domain", "href"))
    if url:
        return f"正在打开网页: {_domain_label(url)}"
    action = _find_payload_value(payload, ("action", "title", "step", "label"))
    if browser_event and action:
        return f"正在浏览器操作: {_action_label(action)}"
    blob = json.dumps(payload, ensure_ascii=False).lower()
    if any(key in blob for key in ("search", "web_search", "搜索", "检索")):
        return "正在检索网页..."
    tool = payload.get("tool") or payload.get("tool_name") or payload.get("name")
    if isinstance(tool, dict):
        tool = tool.get("name") or tool.get("tool") or tool.get("type")
    if tool and not browser_event:
        detail = _find_payload_value(payload, ("command", "cmd", "title", "label", "path"))
        if detail and detail != str(tool):
            return f"正在执行工具: {tool} · {detail[:60]}"
        return f"正在执行工具: {tool}"
    if "thinking" in name:
        return "正在思考..."
    if action:
        return f"正在浏览器操作: {_action_label(action)}"
    return "正在浏览器操作..." if browser_event else "正在处理..."

def _emit_text(text: str | None, callback: Callable[[str], None] | None,
               last: list[float]) -> bool:
    """Invoke the callback at most once per throttle window; never break the reply."""
    if callback is None or not text:
        return False
    now = time.monotonic()
    if now - last[0] < PROGRESS_THROTTLE_SECONDS:
        return False
    last[0] = now
    try:
        callback(text)
        return True
    except Exception:  # noqa: BLE001 - progress is best effort
        return False

def _emit_progress(event: dict, callback: Callable[[str], None] | None, last: list[float]) -> None:
    """Translate and throttle one execution event."""
    _emit_text(_progress_text(event), callback, last)

def _silent_heartbeat(started_at: float, last_event_at: float,
                       last_notice_at: float, now: float, site: str = "") -> str | None:
    """Return a throttled Chinese heartbeat when Muse stays silent too long."""
    silent = now - last_event_at
    if silent < SILENT_PROGRESS_SECONDS:
        return None
    if now - last_notice_at < SILENT_NOTICE_INTERVAL_SECONDS:
        return None
    elapsed = int(max(0.0, now - started_at))
    label = f"{elapsed // 60}分{elapsed % 60:02d}秒" if elapsed >= 60 else f"{elapsed}秒"
    if silent >= SILENT_STALL_SECONDS:
        where = f"当前停在 {site}，" if site else ""
        return (f"已等待 {label} 无新进度（{where}可能卡在网页验证或待审批，"
                "可点「看 VM」接管或「停止」）")
    return f"已运行 {label}，等待 Muse 返回下一步..."

def _browser_progress_snapshot(gateway) -> tuple[str, str, str] | None:
    """Best-effort read of Meta VM's live browser step from computer.context."""
    try:
        ctx = gateway.call_json("computer.context", timeout=5)
    except Exception:  # noqa: BLE001 - optional enrichment, never breaks reply
        return None
    tasks = ctx.get("tasks") if isinstance(ctx, dict) else None
    if not isinstance(tasks, list) or not tasks:
        return None
    picked = next((t for t in tasks if isinstance(t, dict) and t.get("owner_kind") == "main_agent"), None)
    if picked is None:
        return None
    site = picked.get("current_site") if isinstance(picked.get("current_site"), dict) else {}
    domain = str(site.get("domain") or _domain_label(str(site.get("url") or ""))).strip()
    title = str(site.get("page_title") or "").strip()[:32]
    activity = str(picked.get("activity_title") or picked.get("display_status") or "").strip()[:40]
    step = int(picked.get("step_count") or 0)
    if not domain or domain == "newtab":
        return None
    sig = f"{picked.get('browser_task_id')}|{step}|{domain}|{title}|{activity}"
    step_tag = f"第{step}步" if step > 0 else "运行中"
    label = f"{title} ({domain})" if title and title != domain else domain
    text = f"🌐 浏览器({step_tag}) · {label}" + (f" · {activity}" if activity else "")
    return sig, text[:120], domain

def _event_mentions_media(event: dict) -> bool:
    """Detect media tool activity from an event name or its payload keywords."""
    payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
    blob = f"{event.get('event_name') or ''} {json.dumps(payload, ensure_ascii=False)}".lower()
    return any(key in blob for key in _MEDIA_EVENT_KEYS)


def _is_media_generation_event(event: dict) -> bool:
    """Detect image/video generation tool events without hijacking screenshots."""
    name = str(event.get("event_name") or "").lower()
    if any(key in name for key in ("screenshot", "browser", "computer")):
        return False
    payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
    tool = payload.get("tool") or payload.get("tool_name") or payload.get("name") or ""
    if isinstance(tool, dict):
        tool = tool.get("name") or tool.get("tool") or tool.get("type") or ""
    identity = f"{name} {tool}".lower()
    return any(key in identity for key in ("media", "video", "image")) and (
        "generat" in identity or "media" in identity
    )


def _expects_media_followup(rich: dict, saw_media_tool: bool) -> bool:
    """Return True only when a reply likely precedes trailing media attachments."""
    if rich.get("files"):
        return False
    if saw_media_tool:
        return True
    return bool(_MEDIA_FOLLOWUP_RE.search(str(rich.get("text") or "")))


def _file_key(item: dict) -> str:
    """Return a stable dedupe key for one attachment row."""
    return str(item.get("path") or item.get("file_id") or item.get("url") or item.get("name") or "")


def _event_files(event: dict) -> list[dict]:
    """Extract attachment rows from one event payload, falling back to the bridge."""
    payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
    rows = payload.get("files")
    if not isinstance(rows, list):
        try:
            rich = _event_to_rich(event)
        except Exception:  # noqa: BLE001 - malformed non-reply events must be ignored
            return []
        rows = (rich or {}).get("files")
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def _collect_followup_files(gateway, scope: dict, after_seq: int, grace_seconds: float = 2.0,
                            cancel_event: threading.Event | None = None) -> tuple[list[dict], int]:
    """Poll briefly for media files that arrive just after the reply text."""
    files: list[dict] = []
    seen: set[str] = set()
    max_seq = after_seq
    deadline = time.monotonic() + max(0.0, grace_seconds)
    while True:
        try:
            history = gateway.call_json("chat.history", body={"limit": 20, **scope}, timeout=15)
        except (TimeoutError, OSError):
            history = {}
        events = history.get("chat_events") if isinstance(history, dict) else None
        for event in sorted(events if isinstance(events, list) else [], key=lambda item: item.get("seq", 0)):
            seq = int(event.get("seq") or 0)
            if seq <= after_seq:
                continue
            max_seq = max(max_seq, seq)
            for item in _event_files(event):
                key = _file_key(item)
                if key and key not in seen:
                    seen.add(key)
                    files.append(item)
        if files or time.monotonic() >= deadline:
            return files, max_seq
        if cancel_event is not None and cancel_event.wait(0.35):
            return files, max_seq
        if cancel_event is None:
            time.sleep(0.35)


def _merge_followup_files(gateway, rich: dict, scope: dict, saw_media_tool: bool,
                          cancel_event: threading.Event | None = None) -> dict:
    """Merge trailing media attachments into a reply that mentioned them."""
    if not _expects_media_followup(rich, saw_media_tool):
        return rich
    files, max_seq = _collect_followup_files(
        gateway, scope, int(rich.get("seq") or 0), cancel_event=cancel_event
    )
    if files:
        rich["files"] = files
        rich["seq"] = max(int(rich.get("seq") or 0), max_seq)
    return rich


def _track_session(history: dict, scope: dict) -> None:
    """Adopt the session id Muse reports so later polls stay in one thread."""
    if not scope.get("session_id") and isinstance(history.get("session_id"), str):
        scope["session_id"] = str(history["session_id"])


def _emit_draft(event: dict, baseline: int, last_draft: list[str],
                on_progress, last_progress: list[float]) -> None:
    """Surface a growing assistant draft so a long wait reads like live typing."""
    seq = int(event.get("seq") or 0)
    draft = _draft_snapshot(event) if seq >= baseline else None
    if draft and draft != last_draft[0]:
        last_draft[0] = draft
        _emit_text(f"✍️ {draft}", on_progress, last_progress)


class _DeltaInbox:
    """Background chat.subscribe reader that queues delta events as they arrive."""

    def __init__(self, agent, timeout: float, session_id: str | None = None):
        self.agent = agent
        self.timeout = timeout
        self.session_id = session_id
        self.events: queue.Queue = queue.Queue()
        self.ready = threading.Event()
        self._closed = threading.Event()
        self._gateway = None
        self._thread: threading.Thread | None = None

    def start(self) -> "_DeltaInbox":
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return self

    @property
    def closed(self) -> bool:
        return self._closed.is_set()

    def close(self, timeout: float = 2.0) -> None:
        """Release the subscription: mark closed, drop the socket, join the reader."""
        self._closed.set()
        gateway, self._gateway = self._gateway, None
        if gateway is not None:
            try:
                gateway.close()
            except Exception:  # noqa: BLE001 - release must never raise
                pass
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=max(0.0, timeout))

    def _run(self) -> None:
        body = {"capabilities": ["chat_cancel", "delta_stream"]}
        if self.session_id:
            body["session_id"] = self.session_id
        try:
            with _session(self.agent, slot="chat-sub", use_pool=False) as gateway:
                self._gateway = gateway
                if self._closed.is_set():
                    self.ready.set()
                    return
                self.ready.set()
                gateway.subscribe_raw(
                    "chat.subscribe", body=body, max_records=4000,
                    idle_timeout=max(20.0, self.timeout),
                    overall_timeout=self.timeout + 30,
                    on_record=self.events.put,
                )
        except Exception as error:  # noqa: BLE001
            if not self._closed.is_set():
                self.events.put(error)
        finally:
            self._gateway = None
            self.events.put(StopIteration)


def _new_delta_state(scope: dict) -> dict:
    """Fresh per-call delta accumulator; reply text is isolated per message id."""
    return {"session": scope.get("session_id") or "", "message_id": "", "text": "",
            "texts": {}, "emit_at": 0.0}


def _drain_deltas(inbox: "_DeltaInbox | None", state: dict,
                  on_progress: Callable[[str], None] | None,
                  last_progress: list[float]) -> None:
    """Mirror growing reply text from queued delta events into live progress."""
    if inbox is None:
        return
    while True:
        try:
            item = inbox.events.get_nowait()
        except queue.Empty:
            return
        if item is StopIteration:
            return
        if isinstance(item, Exception):
            return  # subscription is an enhancement; history polling stays authoritative
        try:
            event = json.loads(item)
        except (json.JSONDecodeError, TypeError, UnicodeDecodeError):
            continue
        if not isinstance(event, dict):
            continue
        name = str(event.get("event") or "")
        payload = event["payload"] if isinstance(event.get("payload"), dict) else {}
        owner = str(payload.get("session_id") or "")
        if state["session"] and owner and owner != state["session"]:
            continue
        texts = state.setdefault("texts", {})
        if name == "delta.message_start":
            started = str(payload.get("message_id") or "")
            if started:
                state["message_id"] = started
                texts.setdefault(started, "")
        elif name == "delta.text_append":
            owner_msg = str(payload.get("message_id") or state["message_id"])
            if owner_msg:
                texts[owner_msg] = texts.get(owner_msg, "") + str(payload.get("text") or "")
        elif name == "delta.message_done":
            finished = str(payload.get("message_id") or state["message_id"])
            transcript = payload.get("transcript")
            if finished and not texts.get(finished) and isinstance(transcript, dict):
                texts[finished] = str(transcript.get("text") or "")
        current = texts.get(state["message_id"], "")
        state["text"] = current
        if on_progress is not None and current and time.time() - state["emit_at"] >= 0.5:
            state["emit_at"] = time.time()
            on_progress(f"✍️ {current[-240:]}")

def _emit_heartbeat(started_at: float, last_event_at: float, last_notice_at: float,
                    now: float, active_site: str, on_progress: Callable[[str], None] | None,
                    last_progress: list[float]) -> float:
    """Emit the silence heartbeat when due; return the new notice timestamp."""
    text = _silent_heartbeat(started_at, last_event_at, last_notice_at, now, active_site)
    if text and _emit_text(text, on_progress, last_progress):
        return now
    return last_notice_at


def _await_rich(gateway, baseline: int, scope: dict, timeout: float,
                on_progress: Callable[[str], None] | None = None,
                cancel_event: threading.Event | None = None,
                inbox: "_DeltaInbox | None" = None) -> dict:
    """Poll history + live VM browser context until one assistant reply is final."""
    now_wall = time.time()
    # Idle budget: activity pushes the deadline out; cap guards true hangs.
    deadline = now_wall + max(1.0, timeout)
    hard_deadline = now_wall + max(timeout, settings.muse_reply_max_seconds)
    last_progress = [0.0]
    saw_media_tool = False
    started_at = last_event_at = last_notice_at = last_vm_poll = time.monotonic()
    max_seq, last_vm_sig, active_site, last_draft = baseline, "", "", [""]
    delta_state = _new_delta_state(scope)
    while time.time() < deadline:
        if cancel_event is not None and cancel_event.is_set():
            raise MuseCancelledError("已手动停止生成")
        _drain_deltas(inbox, delta_state, on_progress, last_progress)
        history = gateway.call_json("chat.history", body={"limit": 20, **scope}, timeout=15)
        _track_session(history, scope)
        events = sorted(history.get("chat_events", []), key=lambda event: event.get("seq", 0))
        for event in events:
            seq = int(event.get("seq") or 0)
            if seq > max_seq:
                max_seq, last_event_at = seq, time.monotonic()
                if not saw_media_tool and _event_mentions_media(event):
                    saw_media_tool = True
                deadline = min(hard_deadline, max(deadline, time.time() + timeout))
                _emit_progress(event, on_progress, last_progress)
            _emit_draft(event, baseline, last_draft, on_progress, last_progress)
            if _is_reply(event, baseline):
                rich = _event_to_rich(event)
                if rich is not None:
                    rich.setdefault("session_id", scope.get("session_id"))
                    return _merge_followup_files(gateway, rich, scope, saw_media_tool, cancel_event)
        now = time.monotonic()
        if on_progress is not None and (now - last_vm_poll) >= 3.0:
            last_vm_poll = now
            snap = _browser_progress_snapshot(gateway)
            if snap and snap[0] != last_vm_sig:
                last_vm_sig, active_site, last_event_at = snap[0], snap[2], now
                deadline = min(hard_deadline, max(deadline, time.time() + timeout))
                _emit_text(snap[1], on_progress, last_progress)
        last_notice_at = _emit_heartbeat(started_at, last_event_at, last_notice_at, now,
                                         active_site, on_progress, last_progress)
        if cancel_event is not None and cancel_event.wait(0.35):
            raise MuseCancelledError("已手动停止生成")
        if cancel_event is None:
            time.sleep(0.35)
    raise MuseTimeoutError("等待 Meta Muse 回复超时")

def _send_rich_once(agent, params: dict, scope: dict, timeout: float, use_pool: bool,
                    on_progress: Callable[[str], None] | None = None,
                    cancel_evt=None) -> dict:
    """Send one message and stream subscription deltas while awaiting the reply."""
    if cancel_evt is not None and cancel_evt.is_set():
        raise MuseCancelledError("已手动停止生成")
    inbox = _DeltaInbox(agent, timeout, scope.get("session_id")).start()
    try:
        inbox.ready.wait(4.0)
        with _session(agent, slot="chat", use_pool=use_pool) as gateway:
            history = gateway.call_json("chat.history", body={"limit": 1, **scope}, timeout=15)
            baseline = max((int(event.get("seq") or 0) for event in history.get("chat_events", [])), default=0)
            gateway._open("chat.stream", body=params)  # noqa: SLF001 - documented workflow
            return _await_rich(gateway, baseline, scope, timeout, on_progress,
                               cancel_event=cancel_evt, inbox=inbox)
    finally:
        inbox.close()

def send_message_rich(agent, text: str, session_id: str | None = None, timeout: float | None = None,
                      on_progress: Callable[[str], None] | None = None,
                      in_reply_to: str | None = None, cancel_event=None) -> dict:
    """Send a chat message and return text, option widgets, files, card and seq."""
    if timeout is None:
        timeout = settings.muse_reply_idle_timeout_seconds
    params = {"items": [{"type": "text", "text": text}], "node_id": _node_id(), "capabilities": {}}
    if in_reply_to:
        params["in_reply_to"] = in_reply_to
    scope = {"session_id": session_id} if session_id else {}
    if session_id:
        params["session_id"] = session_id
    aid = getattr(agent, "id", None)
    # A per-run token registered at claim time wins; only run-less sends
    # (openai-compat, secret delivery) fall back to the agent-scoped token.
    own_token = cancel_event is None
    cancel_evt = _begin_cancel_event(aid) if own_token else cancel_event
    once_kwargs = {"on_progress": on_progress}
    if "cancel_evt" in inspect.signature(_send_rich_once).parameters:
        once_kwargs["cancel_evt"] = cancel_evt
    try:
        try:
            return _send_rich_once(agent, params, scope, timeout, use_pool=True,
                                   **once_kwargs)
        except MuseDirectError as err:
            if isinstance(err, (MuseAuthError, MuseCancelledError, MuseTimeoutError, MuseRateLimitError, MuseChallengeError)):
                raise
            return _send_rich_once(agent, params, scope, timeout, use_pool=False,
                                   **once_kwargs)
    finally:
        if own_token:
            _clear_cancel_event(aid, cancel_evt)

def cancel_chat(agent, session_id: str | None = None) -> dict:
    """Ask Meta Muse to abort the current generation without blocking on the chat lock."""
    body = {"session_id": session_id} if session_id else {}
    with _session(agent, slot="approval") as gateway:
        return gateway.call_json("chat.cancel", body=body, timeout=15) or {"ok": True}


__all__ = [
    "_node_id",
    "_is_commentary",
    "_is_reply",
    "_send_once",
    "RichReply",
    "send_message",
    "list_chat_events",
    "rich_message",
    "create_session",
    "list_meta_sessions",
    "_clean_muse_text",
    "_event_to_rich",
    "_find_payload_value",
    "_domain_label",
    "_action_label",
    "_progress_text",
    "_emit_text",
    "_emit_progress",
    "_silent_heartbeat",
    "_browser_progress_snapshot",
    "_event_mentions_media",
    "_is_media_generation_event",
    "_expects_media_followup",
    "_collect_followup_files",
    "_merge_followup_files",
    "_await_rich",
    "_send_rich_once",
    "_DeltaInbox",
    "_drain_deltas",
    "send_message_rich",
    "cancel_chat",
]
