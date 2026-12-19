"""Regression tests for Meta Muse Secure Store credential-capture cards."""

from app.core.db import SessionLocal
from sqlalchemy import select

from app.models import Agent, ChannelMember, InteractionRequest, Message
from app.services.muse_direct_runtime import credential_cards
from tests.e2e_support import channel, member


def _event(completed: bool = False) -> dict:
    return {
        "message_id": "event-message-1",
        "payload": {
            "data": {
                "type": "credentials_vault",
                "id": "browser-login-capture-test",
                "title": "Secure Store",
                "subtitle": "Sign in to console.sakana.ai",
                "data": {
                    "url": "https://agent.meta.ai/connect/browser-credentials#capture=test",
                },
            },
            "state": {
                "data": {
                    "credential_capture_completed": completed,
                    "credential_capture_method": "google",
                },
                "version": 1,
            },
        },
    }


def _agent_with_channel(client, admin_headers, agent_factory):
    agent = agent_factory(transport="muse_direct", muse_cookie="hatch_sess=fake-cookie-123")
    group = channel(client, admin_headers, "credential-cards")
    member(client, admin_headers, group["id"], agent["id"])
    return agent


def test_sync_credential_card_creates_visible_external_action(
    client, admin_headers, agent_factory, monkeypatch
):
    agent = _agent_with_channel(client, admin_headers, agent_factory)
    monkeypatch.setattr(
        credential_cards.muse_direct_client,
        "list_chat_events",
        lambda *args, **kwargs: [_event()],
    )
    with SessionLocal() as db:
        created, resolved = credential_cards.sync_agent_credential_cards(db, db.get(Agent, agent["id"]))
        assert len(created) == 1
        assert resolved == []
        card = created[0]
        message = db.get(Message, card.message_id)
        assert card.kind == "external_action"
        assert card.status == "pending"
        assert card.action_url.startswith("https://agent.meta.ai/connect/browser-credentials")
        assert message is not None and message.msg_type == "approval"
        assert card.title == "安全登录卡 · Secure Store"


def test_completed_credential_card_marks_pending_card_continued(
    client, admin_headers, agent_factory, monkeypatch
):
    agent = _agent_with_channel(client, admin_headers, agent_factory)
    events = [_event()]
    monkeypatch.setattr(
        credential_cards.muse_direct_client,
        "list_chat_events",
        lambda *args, **kwargs: events,
    )
    with SessionLocal() as db:
        created, resolved = credential_cards.sync_agent_credential_cards(db, db.get(Agent, agent["id"]))
        card_id = created[0].id
        assert resolved == []
        events[:] = [_event(completed=True)]
        created, resolved = credential_cards.sync_agent_credential_cards(db, db.get(Agent, agent["id"]))
        assert created == []
        assert [item.id for item in resolved] == [card_id]
        card = db.get(InteractionRequest, card_id)
        assert (card.status, card.decision_choice, card.resolved_by) == (
            "continued",
            "google",
            "muse",
        )
        assert card.resolved_at is not None


def test_completed_card_without_local_record_is_not_backfilled(
    client, admin_headers, agent_factory, monkeypatch
):
    agent = _agent_with_channel(client, admin_headers, agent_factory)
    monkeypatch.setattr(
        credential_cards.muse_direct_client,
        "list_chat_events",
        lambda *args, **kwargs: [_event(completed=True)],
    )
    with SessionLocal() as db:
        assert credential_cards.sync_agent_credential_cards(db, db.get(Agent, agent["id"])) == ([], [])
        assert db.query(InteractionRequest).filter_by(agent_id=agent["id"]).count() == 0


def test_sync_credential_card_reads_member_channel_session(
    client, admin_headers, agent_factory, monkeypatch
):
    agent = _agent_with_channel(client, admin_headers, agent_factory)
    group = channel(client, admin_headers, "credential-cards-session")
    joined = member(client, admin_headers, group["id"], agent["id"])
    with SessionLocal() as db:
        row = db.scalar(select(ChannelMember).where(ChannelMember.id == joined["id"]))
        row.meta_session_id = "member-session-1"
        db.commit()
    seen = []

    def fake_list(agent, session_id=None, limit=None):
        seen.append(session_id)
        return [_event()]

    monkeypatch.setattr(credential_cards.muse_direct_client, "list_chat_events", fake_list)
    with SessionLocal() as db:
        created, resolved = credential_cards.sync_agent_credential_cards(db, db.get(Agent, agent["id"]))
        assert [item.channel_id for item in created] == [group["id"]]
        assert resolved == []
    assert seen == ["member-session-1"]
