"""IDENTITY.md vibe resolution and persistence."""

from types import SimpleNamespace

from app.services import workspace_service


def _agent(**overrides):
    """Build a minimal agent stand-in for persona rendering."""
    base = dict(
        id=1,
        display_name="Alice",
        handle="alice",
        role="worker",
        system_prompt="",
        persona_synced_at=None,
        identity_vibe="",
    )
    base.update(overrides)
    return SimpleNamespace(**base)


class _FakeDB:
    """Count commits without touching a real database."""

    def __init__(self) -> None:
        self.commits = 0

    def commit(self) -> None:
        self.commits += 1


def test_resolve_identity_vibe_maps_role():
    """Known roles get a stable, role-specific descriptor."""
    assert workspace_service.resolve_identity_vibe("engineer") == "Direct, pragmatic and rigorous"


def test_resolve_identity_vibe_prefers_explicit_value():
    """An explicit vibe always wins over the role mapping."""
    assert workspace_service.resolve_identity_vibe("engineer", "  沉稳克制  ") == "沉稳克制"


def test_resolve_identity_vibe_unknown_role_uses_default():
    """Unknown roles fall back to the generic descriptor."""
    assert workspace_service.resolve_identity_vibe("astronaut") == "Warm and friendly"


def test_resolve_identity_vibe_handles_mixed_case_role():
    """Role matching is case-insensitive."""
    assert workspace_service.resolve_identity_vibe("Researcher") == "Curious, methodical and exact"


def test_compose_identity_uses_role_vibe():
    """IDENTITY.md carries the mapped vibe in its frontmatter."""
    text = workspace_service._compose_identity(_agent(), "Alice", "researcher", "研究", "", "")
    assert 'vibe: "Curious, methodical and exact"' in text


def test_compose_identity_honors_explicit_vibe():
    """An explicit vibe overrides the role mapping in the rendered file."""
    text = workspace_service._compose_identity(_agent(), "Alice", "researcher", "", "", "冷静")
    assert 'vibe: "冷静"' in text


def test_burn_persona_files_persists_resolved_vibe(monkeypatch):
    """Burning persona files stores the resolved vibe on the agent row."""
    agent = _agent()
    db = _FakeDB()
    monkeypatch.setattr(
        workspace_service.muse_direct_client, "write_workspace_file", lambda *args: None
    )
    monkeypatch.setattr(workspace_service, "_reindex_after_write", lambda _agent: None)
    workspace_service.burn_persona_files(
        db, agent, "Alice", "designer", "做设计",
        vibe="", write_team_rules=False, backup_before_burn=False,
    )
    assert agent.identity_vibe == "Imaginative, detail-driven and playful"
    assert db.commits == 1


def test_burn_persona_files_persists_explicit_vibe(monkeypatch):
    """An explicit vibe survives the burn unchanged."""
    agent = _agent()
    db = _FakeDB()
    monkeypatch.setattr(
        workspace_service.muse_direct_client, "write_workspace_file", lambda *args: None
    )
    monkeypatch.setattr(workspace_service, "_reindex_after_write", lambda _agent: None)
    workspace_service.burn_persona_files(
        db, agent, "Alice", "worker", "做事",
        vibe="温柔但坚定", write_team_rules=False, backup_before_burn=False,
    )
    assert agent.identity_vibe == "温柔但坚定"
