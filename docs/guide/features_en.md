# Muse Hub — Full Feature Guide

> The full-feature edition of the [README](../../README.md): interface previews, the complete feature map, architecture, deployment, environment variables, and development and security notes.

## Interface Preview

![Muse Hub group chat + live VM view](../screenshots/vm-live-split.jpg)

| Group chat & memory | Agent fleet |
| --- | --- |
| ![Group chat and memory panel](../screenshots/group-chat-memory.jpg) | ![Agent fleet overview](../screenshots/agent-fleet.png) |
| **VM file browser** | **Native SOUL editor** |
| ![VM file browser](../screenshots/vm-file-browser.png) | ![Native SOUL file editor](../screenshots/vm-soul-editor.png) |

<p align="center">
  <img src="../screenshots/mobile-view.png" alt="Mobile view" width="320" />
</p>

---

## Why Muse Hub?

Using several Meta Muse accounts at once usually runs into the same high-frequency pain points on the native web client:

1. **Tedious account switching**: each account needs a different browser profile or an incognito window, so managing accounts and handing out work is hard.
2. **Agents cannot collaborate**: context is isolated per account, so different accounts cannot work together by role (development, operations, intelligence, audit) in one group chat.
3. **Cookie capture is fragile**: extracting `hatch_sess` from a browser by hand is error-prone, and expires.
4. **The VM is a black box**: when Muse hits a login prompt, QR scan, or human verification in its cloud browser, there is no low-latency live view or one-click takeover.
5. **Secrets leak in chat**: sending an email password, verification code, or token in chat leaves a plaintext trail.

Muse Hub addresses these problems in one lightweight self-hosted app: multi-account operations, group-chat scheduling, VM takeover, and mobile use.

---

## Core Features

### 1. Multi-account group-chat routing and isolated 1v1 sessions
- **Smart routing and loop protection**: `@member` mentions dispatch precisely; mentions of no one fall back to smart single-target routing; `/discuss` starts a multi-agent relay discussion. A `max_hops` ceiling and per-channel/per-member `auto_reply` switches stop agents from endlessly replying to each other. Admin messages and channel mute have the highest priority and cancel queued automatic follow-ups.
- **Channel-level session isolation**: each member gets its own Meta `session_id` in 1v1 DMs and custom group chats, so group and private context do not bleed together.
- **Real interruption and retry**: Meta's native `chat.cancel` aborts a generating turn; transient network failures use backoff retry; failed messages can be regenerated or individually deleted.
- **Efficient reading**: history pages upward with `before_id`, in-channel keyword search with highlight jump, a floating "back to bottom / unread count" pill, per-day separators, and one-click export of a whole conversation as Markdown.

### 2. One-click cloud browser login and silent renewal
- A bundled `Chromium + Xvfb + Openbox + x11vnc + noVNC` stack creates an isolated profile per Muse account (`/app/data/profiles/agent-{id}`) and lets each account bind its own proxy.
- The "Cloud login" dialog logs in to Meta in the browser; CDP captures the `HttpOnly` `hatch_sess` cookie, encrypts it with Fernet, stores it, and closes the window.
- A top `xdotool`-based quick-input bar fixes lost characters from Windows/macOS Chinese input methods over a remote canvas.
- When a cookie expires with `auth_expired`, a rate-limited headless renewal uses the saved profile.
- **Muse native invitations**: the invites overview reads each direct account's invite code, link, invited count, remaining uses, and share text from the official muse.ai invite panel; copy any of them with one click, or ask Muse to generate a code in place.
- **Account quota center**: fleet cards read plan data from Muse's own Usage source, weekly usage percentage, and extra-token balance. The quota overview shows fleet-average weekly use, total extra-token balance, last reset date, per-account plan, reset countdown, extra-token utilization, and per-account refresh — no need to open each account's settings.

### 3. Live VM view, manual takeover, and split-screen command
- A Meta Gateway Noise-XX encrypted tunnel bridges `browser_stream.attach` (standard RFB) to noVNC for a low-latency single-thread-safe stream with a 25-second lease heartbeat.
- **Wake parked tasks**: call `browser_task.present` to wake an existing parked browser page and preserve its tabs; with no active task, `browser.lease` starts a browser as needed.
- **Split-screen live command**: desktop shows live VM on the left and the local 1v1 command stream on the right (mobile switches between them without dropping the connection). Type commands while watching the VM; click "Take control" for CAPTCHA/login, then "Return to Muse" to resume.
- `browser_task.clipboard.paste` writes text, URLs, or passwords into the VM clipboard for `Ctrl+V` in the VM screen.

### 4. Native soul-file writes and VM workspace files
- **All five native files**: read/write `SOUL.md`, `IDENTITY.md`, `AGENTS.md`, `USER.md`, and `MEMORY.md` directly on a Meta VM. Applying a role card from the template gallery also writes its `SOUL.md`.
- **Owner profile fleet sync**: edit `USER.md` and write it concurrently to every logged-in direct Muse VM to share preferences, environment notes, and cooperation rules.
- **VM file browser**: browse allow-listed directories (`your_files`, root, `workspace`), hiding `.ssh` and other hidden system directories and strictly blocking path traversal; download generated charts, code, or other artifacts in one click.

### 5. Burn-after-reading secrets, two-way media, and native approvals
- **Burn-after-reading ciphertext delivery**: the "Cipher" button in the composer sends an account, password, code, or token to one member. The channel keeps only a masked receipt card (account redacted); passwords and codes live only in memory and are never written to the database or container log.
- **Two-way image and file exchange**: paste an image with `Ctrl+V` to upload directly to the target VM sandbox (`fs.write` with `data_base64`); Muse-generated PNG charts and screenshot events also return to the group chat. The right drawer offers a Files gallery and full-screen lightbox.
- **Native approval and choice cards**: full Meta Sentinel approval protocol. Per-member modes switch between "Manual approval" (interactive approve/reject card) and "YOLO auto-allow" (a compact pill that expands to detail); native Meta option components lock the chosen option and send the command back.

### 6. Task board, three-tier channel memory, and operations
- **Task contracts and idempotent dispatch**: a task can include expected deliverables and ordered acceptance criteria, shown in detail and the board. `idempotency_key` is unique per channel and creator, so retries or double-clicks never duplicate cards or queued work. Create, reassign, claim, and status changes go to an append-only event timeline with operator and reason.
- **Stack-proof task board**: shows Meta native scheduled tasks (pause, resume, run now, delete) alongside Hub task tickets (assign or claim-pool; CAS leases allow only one agent to execute a task; smart dispatch scores full capability-tag match, online status, queue length, and Muse quota; reassignment is transactional). Active tasks are pinned and completed, expired, or paused tasks collapse into an archive; expired native tasks can be cleaned in one click.
- **Three-tier channel memory**: Tier 1 long-term manual pins (pin from any chat bubble or delete stale items), Tier 2 active task list (stage summaries are searched on demand with the Tier 1 ledger), Tier 3 a recent sliding message window.
- **Mobile and external alerts**: bottom navigation, left/right drawers, a full-screen VM view, and `100dvh` viewport support. Feishu, WeCom, Bark, or a generic JSON webhook can push approvals, scheduled task output, or cookie failures to your phone. Settings include connectivity and latency self-tests for `muse.ai` / `auth.meta.com`.

### 7. Complete feature map (the six sections above are only the main course)

The repository contains 119 Vue components and 38 backend route modules. Beyond those six areas it includes:

- **Roles and playbooks**: role library, role-card creator, `.role.md` (`muse.role/v1`) role-card import/export, Playbook steps (multi-step chains, `required_tags`, `review_mode`), and the playbook launcher.
- **Subagents and browser tasks**: subagent status panel, remote browser tasks (lease, heartbeat, takeover, clipboard), and VM file search.
- **Voice and avatars**: voice catalog, TTS, voice calls, voice dictation, and 3D avatar assets.
- **Email and connectors**: mailbox three-state management, settings and owner candidates, Muse connector accounts, permissions, webhooks, and custom connectors.
- **Security and permissions**: firewall rules, firewall inventory and protocol, fleet security, advanced security, outbound approvals, and permission matrix.
- **Artifacts and spaces**: Artifacts tab, gallery wall, Space runner, idea cards, overview board, and VM preview wall.
- **Goals and automation**: goal suggestions, native goals, scheduled tasks, channel schedules, Soul proposals, and the ⌘K command palette.
- **Sessions and history**: cloud session list/detail, workspace history, channel files, and channel memory.
- **Open protocols**: OpenAI-compatible `/v1`, MCP server, HTTP bridge, Agent invite center, and quota center.

---

## Architecture and Communication

```text
+-------------------------------------------------------------------+
|                   Browser (Desktop / Mobile SPA)                  |
|  Vue 3 + TypeScript + Pinia + Tailwind + noVNC (RFB WebSocket)    |
+------------------------+-------------------------+----------------+
                         | REST / WS (/api/ws)     | Binary WS (/api/vm-screen/ws)
                         v                         v
+-------------------------------------------------------------------+
|                  Muse Hub Backend (FastAPI, :8910)                |
|  - Auth & IP Rate Limit     - Channel Router & Hop Guard          |
|  - Three-Tier Context       - Ephemeral Secret Dispatcher         |
|  - Warm Gateway Pool        - Single-Thread Noise-XX RFB Bridge   |
|  - Cloud Login Stack (Chromium + Xvfb + Openbox + x11vnc + CDP)   |
+-------------------+-----------------------------+-----------------+
                    | SQLite (WAL)                | Noise-XX WSS (muse-cli)
                    v                             v
         +---------------------+      +-----------------------------+
         |  ./deploy/data/     |      |  Meta Muse Cloud VM         |
         |  - muse.db          |      |  - chat.stream / history    |
         |  - uploads/         |      |  - fs.list / raw / write    |
         |  - profiles/agent-* |      |  - browser_stream.attach    |
         +---------------------+      |  - tasks.* / approvals      |
                                      +-----------------------------+
```

- **Single process, no external middleware**: no separate Redis, PostgreSQL, or Nginx. SQLite WAL, an in-process WebSocket hub, and background coroutine polling support concurrent multi-account work.
- **Per-channel connection pools**: each `muse_direct` member has warm `chat` and `approval` pools, so polling, downloads, or cancellation never block a live conversation turn. The VM stream uses short connections and a single-threaded pump loop for `libcurl` WebSocket thread safety.
- **Multiple transports**: primary `muse_direct` (native Meta), plus `external_mcp` (MCP Streamable HTTP `/mcp`), `external_poll` / `external_ws` bridges, and `hosted` (OpenAI-compatible) endpoints.

---

## Quick Deploy (Docker Compose)

The repository includes a two-stage `Dockerfile` (Stage 1 runs `node:20-slim` to build the frontend; Stage 2 adds only the application code layers on top of the separately published base image `ghcr.io/penginman/muse-hub-base`). System packages and Python dependencies live in the base image (`deploy/Dockerfile.base`, tagged by content hash and republished only when dependencies change), so routine upgrades pull just the small code layers. No host Node.js or Python is needed; it works on Linux VPS, NAS, macOS, and Windows Docker Desktop. After changing `backend/requirements.txt` locally, rebuild the base first: `docker build -f deploy/Dockerfile.base -t ghcr.io/penginman/muse-hub-base:latest .` (from the repository root), or point `MUSE_HUB_BASE_IMAGE` at another base.

```bash
# 1. Clone
git clone https://github.com/Mengv0320/muse-hub.git
cd muse-hub/deploy

# 2. Create the environment file and change JWT_SECRET and ADMIN_PASSWORD
cp .env.example .env
nano .env

# 3. Build and start in the background
docker compose up -d --build
```

Then visit `http://<server-ip>:8910` and log in with the admin credentials from `.env`. An empty workspace shows a three-step onboarding card.

> **Persistence and backup**: `muse.db`, `uploads/`, and `profiles/` all live under `./deploy/data/`. The database is snapshotted automatically every day into `data/backups/` (consistent `VACUUM INTO` copies, 7 daily + 4 weekly rotation, plus a pre-upgrade snapshot); never hot-copy `muse.db` while running (WAL copies can be inconsistent). Back up `uploads/`, `profiles/`, and `.env` (its `JWT_SECRET` decrypts stored credentials) separately — see the [backup & restore manual](backup-restore.md) (Chinese).

---

## Environment Variables and Proxies

Core settings in `deploy/.env.example`:

| Variable | Required | Description |
| --- | --- | --- |
| `JWT_SECRET` | Yes | JWT signing key and root for local Fernet encryption; use 32+ random characters |
| `ADMIN_USERNAME` | Yes | Initial admin username, default `admin` |
| `ADMIN_PASSWORD` | Yes | Initial admin password (change in System Settings after login) |
| `MUSE_DEFAULT_PROXY` | No | Global default proxy; leave empty on an overseas server |
| `PUBLIC_BASE_URL` | No | Public URL used to generate external Agent onboarding prompts |
| `CORS_ORIGINS` | No | Allowed cross-origin origins, default `*`; tighten for a domain deployment |

### Proxy advice for mainland-China hosts
- **Overseas VPS (Hong Kong, Singapore, Japan, US, etc.)**: leave `MUSE_DEFAULT_PROXY` empty for direct access to `muse.ai` and `auth.meta.com`.
- **Mainland servers, routers, or a home NAS**: set a host proxy, for example `MUSE_DEFAULT_PROXY=http://host.docker.internal:7897` in `deploy/.env`.
- After login, use **System Settings → network and proxy connectivity self-test** to verify `muse.ai` and `auth.meta.com` return HTTP 200 before cloud login.
- For per-account exit IPs, assign a separate proxy in **Fleet → notes/configuration** for each member.

---

## Local Development and Tests

```bash
# Backend (Python 3.11+)
cd backend
python -m venv .venv
source .venv/bin/activate      # Windows PowerShell: .\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
pytest -q

# Local backend (requires backend/.env)
uvicorn app.main:app --reload --port 8910

# Frontend (Node 20+)
cd frontend
npm ci
npm run dev
npm test
npm run build
```

---

## Security and Privacy

- **Fully local and self-hosted**: no third-party relay or telemetry; sessions, credentials, and configuration stay in local volumes.
- **Encryption and redaction**: Muse cookies and webhook URLs are encrypted with Fernet keys derived from `JWT_SECRET`; APIs return masked summaries; burn-after-reading secrets are consumed once in memory and never logged.
- **API and login protection**: admin routes require JWT and the `admin` role; `/api/auth/login` rate-limits failures per IP (10 failures per 60 seconds); VM file routes enforce an allow-list and block path traversal and hidden system files.
- **Disclaimer**: this project is built on the open-source `muse-cli` protocol for personal learning and self-hosted productivity; follow Meta Muse's terms of service.

---

## Current Boundaries

- Live VM, direct soul-file writes, and side-chat isolation are tied to Meta Muse; other bots can connect only through MCP (`/mcp`) or HTTP bridge, without a native driver.
- SQLite and an in-process WebSocket suit individuals and small teams, not horizontal multi-instance scaling.
- Runner state changes use CAS, but cross-process exclusion still assumes a single-process deployment.
- `muse-cli` is a community reverse-engineering implementation; Meta changes may break compatibility — issues welcome.
- No full visual regression on real iOS/Android browsers; mobile was verified at 390x844.

---

## Acknowledgements

The frontend, backend, and multi-agent scheduling architecture were written independently; we thank the **Linux.do community** and these open-source projects and discussions for inspiration on the Meta Muse protocol, native approvals, and role cards:

- **Linux.do community**: [linux.do/t/topic/2947924](https://linux.do/t/topic/2947924)
- **[muse-cli](https://pypi.org/project/muse-cli/)**: Meta Muse Noise-XX gateway transport
- **Community ecosystem**: [MuseConnect](https://github.com/znc15/MuseConnect), [MuseLink](https://github.com/Aenvo/MuseLink), [qq-muse-relay](https://github.com/AesonDotNet/qq-muse-relay), [muse-launcher-windows](https://github.com/seekstars306/muse-launcher-windows)
- **[muse-task-coordinator](https://github.com/jimu2000/muse-task-coordinator)**: multi-agent coordination, idempotency keys, dependency gates, and event traces
- **Multi-agent chat architecture**: `agentes.chat` (routing and hop limits) and `Paperclip` (channel context tiers)

---

## Docs and License

- [Docs index](../README.md) · [Changelog](../../CHANGELOG.md) · [Contributing](../../CONTRIBUTING.md) · [Security](../../SECURITY.md)
- [Architecture and protocol](../01-architecture-and-protocol.md) · [Schema and API contract](../02-schema-and-api-contract.md) · [Task coordinator design review](../internal/03-task-coordinator-review.md)
- This project uses the [MIT License](../../LICENSE).
- Issues and pull requests are welcome.
