"""Deploy the natural-message + streaming patch to the production host."""

from __future__ import annotations

import os

import hashlib
import sys
import time
from pathlib import Path

import paramiko

HOST = os.environ.get("MUSE_SSH_HOST", "127.0.0.1")
PORT = int(os.environ.get("MUSE_SSH_PORT", "22"))
USER = os.environ.get("MUSE_SSH_USER", "root")
PASSWORD = os.environ.get("MUSE_SSH_PASSWORD", "")
REMOTE = "/opt/muse-hub"
LOCAL = Path(__file__).resolve().parent.parent

FILES = [
    "backend/app/services/muse_direct/chat.py",
    "backend/app/services/muse_direct_runtime/helpers.py",
    "backend/app/services/muse_direct_runtime/prompting.py",
    "frontend/src/components/chat/LiveProgressBar.vue",
    "frontend/src/components/chat/MessageBubble.vue",
]


def md5(path: Path) -> str:
    return hashlib.md5(path.read_bytes()).hexdigest()


def main() -> int:
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(HOST, PORT, USER, PASSWORD, timeout=25)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    sftp = client.open_sftp()

    backup = f"{REMOTE}/backups/pre-p0p1-{stamp}.tar.gz"
    tar_paths = " ".join(files for files in FILES)
    cmd = f"mkdir -p {REMOTE}/backups && tar czf {backup} -C {REMOTE} {tar_paths}"
    _out(client, cmd)

    for rel in FILES:
        local = LOCAL / rel
        remote = f"{REMOTE}/{rel}"
        sftp.put(str(local), remote)
        remote_md5 = _out(client, f"md5sum {remote}").split()[0]
        ok = remote_md5 == md5(local)
        print(f"{'OK ' if ok else 'BAD'} {rel} {remote_md5[:8]}")
        if not ok:
            return 2

    sftp.close()
    print(_out(client, f"cat {REMOTE}/VERSION"))
    print("--- build ---")
    print(_out(client, f"cd {REMOTE}/deploy && docker compose build --pull 2>&1 | tail -6", timeout=900))
    print("--- up ---")
    print(_out(client, f"cd {REMOTE}/deploy && docker compose up -d 2>&1 | tail -6", timeout=300))
    print("--- health ---")
    print(_out(client, "sleep 6; curl -s -m 10 http://127.0.0.1:8910/api/health"))
    print(_out(client, "docker ps --filter name=muse-hub --format '{{.Status}}'"))
    client.close()
    return 0


def _out(client, command: str, timeout: int = 120) -> str:
    _stdin, stdout, stderr = client.exec_command(command, timeout=timeout)
    text = stdout.read().decode("utf-8", "replace")
    err = stderr.read().decode("utf-8", "replace")
    return (text + err).strip()


if __name__ == "__main__":
    sys.exit(main())
