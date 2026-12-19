"""Custom agent avatars: self-only marker, admin upload/reset, fallback."""

import uuid

from app.core.db import SessionLocal
from app.models import Agent, Message
from app.schemas.bridge import AgentMessageIn
from app.services import bridge_service, media_service
from app.services.muse_direct_runtime.prompting import DEFAULT_TEAM_RULES

PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000a49444154789c6360000000020001e221bc3300000000"
    "49454e44ae426082"
)


def _channel_with(client, headers, agents):
    slug = f"avatar-{uuid.uuid4().hex[:8]}"
    channel = client.post(
        "/api/channels", json={"slug": slug, "name": "头像群"},
        headers=headers).json()["data"]
    for agent in agents:
        response = client.post(
            f"/api/channels/{channel['id']}/members",
            json={"agent_id": agent["id"], "auto_reply": True}, headers=headers)
        assert response.status_code == 201, response.text
    return channel


def _post(agent_id, channel_id, content, meta=None):
    with SessionLocal() as db:
        agent = db.get(Agent, agent_id)
        message, result = bridge_service.post_message(
            db, agent, channel_id, AgentMessageIn(content=content), meta=meta)
        return message.id, result


def _avatar_url(client, headers, agent_id):
    data = client.get(f"/api/agents/{agent_id}", headers=headers).json()["data"]
    assert data["hub_avatar_url"] == data["custom_avatar_url"]
    return data["hub_avatar_url"]


def test_marker_sets_only_own_avatar(client, admin_headers, agent_factory):
    me = agent_factory(handle=f"ava-me-{uuid.uuid4().hex[:6]}")
    other = agent_factory(handle=f"ava-ot-{uuid.uuid4().hex[:6]}")
    channel = _channel_with(client, admin_headers, [me, other])
    image = media_service.save_bytes(PNG, "face.png", "image/png")

    # Marker naming someone else still only changes the sender's avatar.
    message_id, result = _post(
        me["id"], channel["id"],
        f"【设置头像】给 @{other['handle']} 换上（其实只能改自己）",
        meta={"attachments": [image]})
    assert result["agent_avatar_update"]["agent_id"] == me["id"]
    assert _avatar_url(client, admin_headers, me["id"]).startswith(
        f"/api/agents/{me['id']}/hub-avatar?v=")
    assert _avatar_url(client, admin_headers, other["id"]) is None
    with SessionLocal() as db:
        assert db.get(Message, message_id) is not None
        assert db.get(Agent, me["id"]).custom_avatar_file_id == image["file_id"]

    fetched = client.get(
        f"/api/agents/{me['id']}/hub-avatar", headers=admin_headers)
    assert fetched.status_code == 200
    assert fetched.content == PNG
    assert fetched.headers["content-type"].startswith("image/png")

    # Member payload carries the override for message/member rendering.
    listed = client.get("/api/channels", headers=admin_headers).json()["data"]
    items = listed["items"] if isinstance(listed, dict) else listed
    mine = next(c for c in items if c["id"] == channel["id"])
    member = next(m for m in mine["members"] if m["agent_id"] == me["id"])
    assert member["hub_avatar_url"]


def test_incomplete_marker_ignored_message_kept(client, admin_headers, agent_factory):
    me = agent_factory(handle=f"ava-no-{uuid.uuid4().hex[:6]}")
    channel = _channel_with(client, admin_headers, [me])
    text_file = media_service.save_bytes(b"hello", "note.txt", "text/plain")

    for content, meta in [
        ("【设置头像】但我没带图片", None),
        ("【设置头像】带的是文本", {"attachments": [text_file]}),
        ("普通消息带图片", {"attachments": [
            media_service.save_bytes(PNG, "x.png", "image/png")]}),
    ]:
        message_id, result = _post(me["id"], channel["id"], content, meta=meta)
        assert "agent_avatar_update" not in result
        with SessionLocal() as db:
            assert db.get(Message, message_id).content == content
    assert _avatar_url(client, admin_headers, me["id"]) is None
    missing = client.get(
        f"/api/agents/{me['id']}/hub-avatar", headers=admin_headers)
    assert missing.status_code == 404


def test_admin_upload_and_reset(client, admin_headers, agent_factory):
    me = agent_factory(handle=f"ava-ad-{uuid.uuid4().hex[:6]}")
    uploaded = client.post(
        f"/api/agents/{me['id']}/hub-avatar",
        files={"file": ("face.png", PNG, "image/png")}, headers=admin_headers)
    assert uploaded.status_code == 200, uploaded.text
    assert uploaded.json()["data"]["hub_avatar_url"]
    assert _avatar_url(client, admin_headers, me["id"])

    bad = client.post(
        f"/api/agents/{me['id']}/hub-avatar",
        files={"file": ("note.txt", b"hi", "text/plain")}, headers=admin_headers)
    assert bad.status_code == 400

    reset = client.post(
        f"/api/agents/{me['id']}/custom-avatar/reset", headers=admin_headers)
    assert reset.status_code == 200, reset.text
    assert reset.json()["data"]["hub_avatar_url"] is None
    assert _avatar_url(client, admin_headers, me["id"]) is None
    gone = client.get(
        f"/api/agents/{me['id']}/hub-avatar", headers=admin_headers)
    assert gone.status_code == 404

    # DELETE form works too, and unauthenticated access is refused.
    client.post(f"/api/agents/{me['id']}/hub-avatar",
                files={"file": ("face.png", PNG, "image/png")},
                headers=admin_headers)
    deleted = client.delete(
        f"/api/agents/{me['id']}/hub-avatar", headers=admin_headers)
    assert deleted.status_code == 200
    assert client.get(f"/api/agents/{me['id']}/hub-avatar").status_code == 401


def test_team_rules_document_avatar_api_first_marker_fallback():
    assert "POST /api/agent-api/avatar" in DEFAULT_TEAM_RULES
    assert "【设置头像】" in DEFAULT_TEAM_RULES
    assert DEFAULT_TEAM_RULES.index(
        "POST /api/agent-api/avatar") < DEFAULT_TEAM_RULES.index("【设置头像】")


def test_hub_set_avatar_alias_marker(client, admin_headers, agent_factory):
    me = agent_factory(handle=f"ava-al-{uuid.uuid4().hex[:6]}")
    channel = _channel_with(client, admin_headers, [me])
    image = media_service.save_bytes(PNG, "alias.png", "image/png")
    _message_id, result = _post(
        me["id"], channel["id"], "[[hub:set-avatar]] 换这个",
        meta={"attachments": [image]})
    assert result["agent_avatar_update"]["agent_id"] == me["id"]
    assert _avatar_url(client, admin_headers, me["id"])
