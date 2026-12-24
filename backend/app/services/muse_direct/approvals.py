"""Meta Sentinel approval protocol adapter."""

import time
from typing import Any

from app.core.config import settings
from app.services.muse_direct.transport import _session


def _fallback_approvals(raw: dict, now_ms: int) -> list[dict]:
    """Best-effort parser used only when muse-cli exposes no bridge module."""
    rows = raw.get("pending_approvals") or raw.get("pending") or []
    result = []
    for item in rows if isinstance(rows, list) else []:
        if not isinstance(item, dict):
            continue
        approval_id = str(item.get("approval_id") or "")
        expires = item.get("request_expires_at_ms") or item.get("expires_at_ms")
        if not approval_id or (isinstance(expires, (int, float)) and expires < now_ms):
            continue
        options = item.get("decision_options")
        result.append({
            "id": approval_id,
            "session_id": item.get("session_id"),
            "title": item.get("summary_title") or item.get("action_label") or "Meta Muse 审批",
            "action": item.get("action_description") or item.get("action_label") or "",
            "summary": item.get("purpose_summary") or item.get("short_explanation") or "",
            "details": {},
            "expires_at_ms": expires if isinstance(expires, (int, float)) else None,
            "revision": item.get("message_revision"),
            "options": [
                {"kind": str(o.get("kind") or ""), "label": str(o.get("label") or o.get("kind") or ""),
                 "scope": o.get("scope") if isinstance(o.get("scope"), (str, dict)) else None}
                for o in options if isinstance(o, dict) and o.get("kind")
            ] if isinstance(options, list) else [
                {"kind": "allow_once", "label": "允许一次", "scope": None},
                {"kind": "deny", "label": "拒绝", "scope": None},
            ],
        })
    return result

def _approval_rows(raw: dict) -> list[dict]:
    """Select the newest pending row for each approval id."""
    if not isinstance(raw, dict):
        return []
    rows = raw.get("pending_approvals")
    if not isinstance(rows, list):
        rows = raw.get("pending")
    if not isinstance(rows, list):
        return []
    newest: dict[str, tuple[float, dict]] = {}
    for item in rows:
        if not isinstance(item, dict):
            continue
        approval_id = str(item.get("approval_id") or "").strip()
        if not approval_id:
            continue
        requested = item.get("requested_at_ms")
        stamp = float(requested) if isinstance(requested, (int, float)) else 0.0
        if approval_id not in newest or stamp >= newest[approval_id][0]:
            newest[approval_id] = (stamp, item)
    return [item for _, item in sorted(newest.values(), key=lambda pair: pair[0])]

def normalize_approvals(raw: dict, now_ms: int) -> list[dict]:
    """Parse egress.approvals through muse-cli's approval_row contract."""
    try:
        from muse_cli.bridge import approval_row
    except ImportError:
        return _fallback_approvals(raw, now_ms)
    parsed = []
    for item in _approval_rows(raw):
        row = approval_row(item, now_ms)
        if row is not None:
            parsed.append(row)
    return parsed

def list_pending_approvals(agent, timeout: float | None = None) -> list[dict]:
    """Read Meta Sentinel approvals for exactly one account."""
    request_timeout = (
        float(timeout) if timeout is not None
        else float(settings.muse_approval_request_timeout_seconds)
    )
    with _session(agent) as gateway:
        raw = gateway.call_json("egress.approvals", body={}, timeout=request_timeout)
        return normalize_approvals(raw, int(time.time() * 1000))

def decide_approval(
    agent,
    external_approval_id: str,
    decision: str,
    always_scope: str | None = None,
    expected_message_revision: int | None = None,
) -> dict:
    """Relay a real decision to Meta Sentinel."""
    body: dict[str, Any] = {
        "approval_id": external_approval_id,
        "decision": decision,
        "notification_channel": "ui",
    }
    if always_scope:
        body["always_scope"] = always_scope
        if decision == "allow_always":
            body["allow_always_scope"] = always_scope
    if expected_message_revision is not None:
        body["expected_message_revision"] = expected_message_revision
    with _session(agent) as gateway:
        return gateway.call_json(
            "egress.approval.decide",
            path_params={"approval_id": external_approval_id},
            body=body,
            timeout=15,
        ) or {"ok": True}

def validate_credentials(agent) -> bool:
    """Open a fresh session and read approvals to prove the cookie/proxy work."""
    with _session(agent, slot="validate", use_pool=False) as gateway:
        gateway.call_json("egress.approvals", body={}, timeout=10)
    return True


__all__ = [
    "_fallback_approvals",
    "_approval_rows",
    "normalize_approvals",
    "list_pending_approvals",
    "decide_approval",
    "validate_credentials",
]
