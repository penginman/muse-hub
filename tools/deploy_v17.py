"""Ship the v1.7 audit-fix tree to the production host and rebuild the image."""

from __future__ import annotations

import os

import sys
import tarfile
import time
from pathlib import Path

import paramiko

HOST = os.environ.get("MUSE_SSH_HOST", "127.0.0.1")
PORT = int(os.environ.get("MUSE_SSH_PORT", "22"))
USER = os.environ.get("MUSE_SSH_USER", "root")
PASSWORD = os.environ.get("MUSE_SSH_PASSWORD", "")
REMOTE = "/opt/muse-hub"
LOCAL = Path(__file__).resolve().parent.parent
ARCHIVE = Path("./.deploy_v17.tar.gz")

INCLUDE = ["backend/app", "frontend/src"]
EXTRA_FILES = [
    "VERSION",
    "frontend/package.json",
    "frontend/package-lock.json",
    "deploy/Dockerfile",
    "deploy/Dockerfile.base",
    "deploy/docker-compose.yml",
]


def build_archive() -> int:
    count = 0
    with tarfile.open(ARCHIVE, "w:gz") as tar:
        for item in INCLUDE:
            base = LOCAL / item
            for path in base.rglob("*"):
                if path.is_file() and "__pycache__" not in path.parts:
                    tar.add(path, arcname=str(path.relative_to(LOCAL)))
                    count += 1
        for rel in EXTRA_FILES:
            tar.add(LOCAL / rel, arcname=rel)
            count += 1
    return count


def out(client, command: str, timeout: int = 120) -> str:
    _stdin, stdout, stderr = client.exec_command(command, timeout=timeout)
    text = stdout.read().decode("utf-8", "replace")
    err = stderr.read().decode("utf-8", "replace")
    return (text + err).strip()


def main() -> int:
    count = build_archive()
    size_mb = ARCHIVE.stat().st_size / 1048576
    print(f"archive: {count} files, {size_mb:.1f} MB")

    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(HOST, PORT, USER, PASSWORD, timeout=25)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    sftp = client.open_sftp()

    backup = f"{REMOTE}/backups/pre-v17-{stamp}.tar.gz"
    print(out(client, f"mkdir -p {REMOTE}/backups && tar czf {backup} -C {REMOTE} backend/app frontend/src VERSION 2>&1 | tail -3"))
    print(f"backup -> {backup}")

    remote_archive = f"/tmp/v17-src-{stamp}.tar.gz"
    sftp.put(str(ARCHIVE), remote_archive)
    sftp.close()
    print(f"uploaded {int(size_mb)} MB")

    print(out(client, f"tar xzf {remote_archive} -C {REMOTE} && rm -f {remote_archive} && echo UNPACKED"))
    print(out(client, f"cd {REMOTE} && cat VERSION && ls frontend/src/composables/useClientPager.ts backend/app/services/muse_direct/native_extras.py"))

    print("--- build ---")
    print(out(client, f"cd {REMOTE}/deploy && docker compose build --pull 2>&1 | tail -8", timeout=1500))
    print("--- up ---")
    print(out(client, f"cd {REMOTE}/deploy && docker compose up -d 2>&1 | tail -6", timeout=300))
    print("--- health ---")
    print(out(client, "sleep 8; curl -s -m 12 http://127.0.0.1:8910/api/health"))
    print(out(client, "docker ps --filter name=muse-hub --format '{{.Status}}'"))
    client.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
