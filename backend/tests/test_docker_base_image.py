"""Docker base-image split (#39): system/dependency layers live in a
separately published base image pinned by content hash, so app releases only
add small code layers and `docker pull` stays cheap. amd64 is the default
arch; arm64 uses a `-arm64` tag suffix."""

import hashlib
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def test_base_image_holds_system_and_dependency_layers():
    base = _read("deploy/Dockerfile.base")
    assert "FROM debian:12-slim" in base
    assert "apt-get install" in base
    for pkg in ("python3", "chromium", "xvfb", "x11vnc", "novnc"):
        assert pkg in base
    assert "python3 -m venv /opt/venv" in base
    assert "COPY backend/requirements.txt" in base
    assert "pip install --no-cache-dir -r requirements.txt" in base
    # Runtime defaults the app layer relies on.
    assert "ENVIRONMENT=production" in base
    assert "WORKDIR /app" in base
    assert "adduser --system" in base and "muse" in base


def test_app_image_is_code_layers_only():
    dockerfile = _read("deploy/Dockerfile")
    # Default base is the published amd64 image; CI pins the hash tag.
    assert re.search(
        r"ARG BASE_IMAGE=ghcr\.io/[^/\s]+/muse-hub-base:latest", dockerfile
    )
    assert "FROM ${BASE_IMAGE}" in dockerfile
    # No system/dependency work may creep back into the app image, or every
    # release would again ship fresh heavy layers.
    assert "apt-get" not in dockerfile
    assert "pip install" not in dockerfile
    assert "FROM debian" not in dockerfile
    # Code layers + runtime contract stay.
    assert "COPY --chown=muse:muse backend/app ./app" in dockerfile
    assert "--from=frontend-builder /web/dist ./static" in dockerfile
    assert "USER muse" in dockerfile
    assert 'CMD ["uvicorn", "app.main:app"' in dockerfile


def test_base_tag_is_content_hash_of_base_inputs():
    out = subprocess.run(
        ["sh", "deploy/base_tag.sh"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert re.fullmatch(r"[0-9a-f]{12}", out)
    expected = hashlib.sha256(
        (ROOT / "deploy/Dockerfile.base").read_bytes()
        + (ROOT / "backend/requirements.txt").read_bytes()
    ).hexdigest()[:12]
    assert out == expected


def test_amd64_workflow_is_single_publish_entry():
    # Standalone base workflow was merged into the amd64 publish workflow.
    assert not (ROOT / ".github/workflows/docker-publish-base.yml").exists()
    amd64 = _read(".github/workflows/docker-publish-amd64.yml")
    assert "branches:" in amd64 and "- main" in amd64
    assert 'tags:\n      - "v*"' in amd64
    for path in (
        "deploy/Dockerfile",
        "deploy/Dockerfile.base",
        "deploy/base_tag.sh",
        "backend/requirements.txt",
        "backend/app/**",
        "frontend/**",
        ".github/workflows/docker-publish-amd64.yml",
    ):
        assert path in amd64
    assert "concurrency:" in amd64
    assert "group: publish-amd64" in amd64
    assert "cancel-in-progress: false" in amd64
    # Base fallback build uses gha cache and never defaults manual runs to latest.
    assert "cache-from: type=gha,scope=base-amd64" in amd64
    assert "cache-to: type=gha,mode=max,scope=base-amd64" in amd64
    assert 'default: "latest"' not in amd64
    assert "refs/heads/main" in amd64


def test_app_workflows_pin_base_and_default_amd64():
    amd64 = _read(".github/workflows/docker-publish-amd64.yml")
    assert "platforms: linux/amd64" in amd64
    assert "BASE_IMAGE=${{ steps.base.outputs.ref }}" in amd64
    assert "deploy/Dockerfile.base" in amd64  # self-heal if base unpublished
    assert "deploy/base_tag.sh" in amd64
    # Existing hash tag is reused, not rebuilt (digest stability).
    assert "imagetools inspect" in amd64

    arm64 = _read(".github/workflows/docker-publish-arm64.yml")
    assert "platforms: linux/arm64" in arm64
    assert "BASE_IMAGE=${{ steps.base.outputs.ref }}" in arm64
    # Arch suffix keeps arm64 base tags from colliding with amd64 ones.
    assert "base_tag.sh)-arm64" in arm64


def test_compose_build_uses_base_image_arg():
    compose = _read("deploy/docker-compose.yml")
    assert "BASE_IMAGE:" in compose
    assert re.search(r"BASE_IMAGE: \$\{MUSE_HUB_BASE_IMAGE:-[^}]+/muse-hub-base:latest\}", compose)
    assert "pull: true" in compose
    for script in ("tools/deploy_p0p1.py", "tools/deploy_v17.py"):
        assert "docker compose build --pull" in _read(script)
