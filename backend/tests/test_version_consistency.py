"""Keep VERSION, backend app_version, frontend package.json and .env.example in sync."""

import json
import re
from pathlib import Path

from app.core.config import settings

ROOT = Path(__file__).resolve().parents[2]


def _version() -> str:
    return (ROOT / "VERSION").read_text(encoding="utf-8").strip()


def test_version_file_is_semver():
    # Fork builds append SemVer build metadata, e.g. 1.1.18+pengin.1.
    assert re.fullmatch(r"\d+\.\d+\.\d+(\+[0-9A-Za-z.-]+)?", _version())


def test_backend_frontend_and_env_example_match_version_file():
    version = _version()
    assert settings.app_version == version
    package = json.loads((ROOT / "frontend" / "package.json").read_text(encoding="utf-8"))
    assert package["version"] == version
    env_example = (ROOT / "backend" / ".env.example").read_text(encoding="utf-8")
    assert f"APP_VERSION={version}" in env_example


def test_changelog_has_current_version_entry():
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert f"## {_version()}" in changelog
