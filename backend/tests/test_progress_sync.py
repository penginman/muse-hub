"""Live progress must keep moving and only warn after real silence."""

from app.services.muse_direct import chat as chat_mod


def test_media_detection_ignores_blob_mentions():
    event = {"event_name": "tool.call", "payload": {
        "tool": "exec", "command": "grep media-generation CHANGELOG.md # generate report"}}
    assert chat_mod._is_media_generation_event(event) is False
    assert "exec" in chat_mod._progress_text(event)
    media = {"event_name": "tool.call", "payload": {"tool": "media_generate"}}
    assert chat_mod._is_media_generation_event(media) is True


def test_heartbeat_warns_only_after_three_minutes_silence():
    # 60s silence: normal heartbeat, no stall wording
    text = chat_mod._silent_heartbeat(0.0, 0.0, -100.0, 60.0)
    assert text and "无新进度" not in text and "1分00秒" in text
    # 200s silence: stall warning
    text = chat_mod._silent_heartbeat(0.0, 0.0, -100.0, 200.0)
    assert text and "无新进度" in text
