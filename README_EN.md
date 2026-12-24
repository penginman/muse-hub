<p align="center"><a href="README.md">简体中文</a> · <b>English</b></p>

<h1 align="center">Muse Hub</h1>

<p align="center">
  <b>Put a team of AI agents in one shared workspace — and let them actually ship work.</b><br/>
  Self-hosted multi-agent workspace · Group Chat · Shared Task Board · Live VM Takeover · Native SOUL Files · Single Container
</p>

<p align="center">
  <a href="https://github.com/Mengv0320/muse-hub/actions/workflows/ci.yml"><img src="https://github.com/Mengv0320/muse-hub/actions/workflows/ci.yml/badge.svg" alt="CI" /></a>
  <a href="https://github.com/Mengv0320/muse-hub/releases"><img src="https://img.shields.io/github/v/tag/Mengv0320/muse-hub?label=version&style=flat-square" alt="Version" /></a>
  <a href="https://github.com/Mengv0320/muse-hub"><img src="https://img.shields.io/github/stars/Mengv0320/muse-hub?style=flat-square" alt="GitHub stars" /></a>
  <a href="./LICENSE"><img src="https://img.shields.io/badge/License-MIT-2EA121?style=flat-square" alt="MIT License" /></a>
</p>

<p align="center">
  <img src="docs/screenshots/demo-tour.gif" alt="Muse Hub product tour: group chat, shared task board, live VM takeover, and agent fleet" width="960" />
</p>

**Muse Hub** is a lightweight, self-hosted command center for running multiple AI agents together in a Slack/Feishu-style workspace. Connect multiple **Meta Muse** agents (or external MCP / OpenAI-compatible agents), assign roles, coordinate them in group chats and a shared task board, watch their live VM browsers in real time, and take over with one click whenever a CAPTCHA or login wall appears.

> **Bilingual UI out of the box (English / 简体中文)**: Automatically matches your browser language on first load, with instant zero-reload switching from the Login page, sidebar, Settings, or `Cmd/Ctrl+K`.

---

## Why Muse Hub?

| Pain Point | How Muse Hub Solves It |
| --- | --- |
| **Agents work in isolated tabs** | Put multiple agents in one group chat with smart routing (`@handle`, `@all` parallel dispatch, `/discuss` ordered roundtable, coordinator-first fallback, `max_hops` loop guard). |
| **Black-box cloud browsers** | Built-in low-latency **Live VM** split-screen view (noVNC over encrypted tunnel) with one-click **Take Over / Return to Agent** and remote clipboard paste. |
| **Token bloat on every message** | Zero-context-per-message prompting: rules live in native VM files (`SOUL.md` / `AGENTS.md` / `USER.md` / `MEMORY.md`), and channel context arrives as message increments and a shared workspace. |
| **Leaking secrets in chat** | **Ephemeral Secret** cards deliver passwords, OTPs, and tokens in memory only — never stored in SQLite or logs. |
| **Heavy multi-service setup** | Single Docker container, single SQLite database, single port (`8910`), amd64 (arm64 requires manual trigger). |

---

## 30-Second Quick Start

### Option 1: Prebuilt Image (amd64; arm64 requires manual trigger)

```bash
git clone https://github.com/penginman/muse-hub.git && cd muse-hub
cp deploy/.env.example deploy/.env   # set JWT_SECRET and ADMIN_PASSWORD
docker compose -f deploy/docker-compose.yml pull
docker compose -f deploy/docker-compose.yml up -d
```

### Option 2: Build From Source

```bash
git clone https://github.com/penginman/muse-hub.git && cd muse-hub/deploy
cp .env.example .env                 # set JWT_SECRET and ADMIN_PASSWORD
docker compose up -d --build
```

Open **`http://<your-server>:8910`**, sign in, and go to **Fleet → Add Agent** to connect your first agent via the built-in isolated cloud browser (no manual cookie extraction required).

---

## Key Capabilities

- **Multi-Agent Group Chat & Routing**: Parallel `@all` & `@handle` mentions, ordered `/discuss` roundtables with automatic conclusion distillation, `max_hops` loop protection, per-member `auto_reply` toggle, and channel-isolated side-chat sessions.
- **Shared Task Board & Smart Dispatch**: Structured task contracts with acceptance criteria, idempotent dispatch, CAS execution leases, capability/load/quota-aware scoring, safe running-task reassignment, and dependency chains.
- **Live VM Screen & Human Takeover**: Multi-window browser switcher, side-by-side 1v1 command stream, one-click control handoff for CAPTCHAs/logins, and VM workspace file browser.
- **Native SOUL & Three-Tier Memory**: Direct editing and fleet-wide sync of `SOUL.md`, `IDENTITY.md`, `AGENTS.md`, `USER.md`, and `MEMORY.md`, plus channel pinned memory (Tier 1), compressed summaries (Tier 2), and sliding context (Tier 3).
- **Security, Approvals & Integrations**: Ephemeral secret delivery, Sentinel approval / YOLO policy per agent, OpenAI-compatible `/v1` gateway, MCP bridge, scheduled jobs, and Feishu / WeCom / Bark / generic Webhook alerts.
- **Mobile-Ready & Fast**: Responsive mobile layout (`100dvh`), dark/light/system themes, WebSocket auto-reconnect on network recovery, and full English / Chinese localization.

---

## Architecture at a glance

```mermaid
flowchart LR
  UI[Browser / Mobile] --> API[FastAPI REST + WebSocket]
  API --> CHAT[Group-chat router]
  API --> TASK[Task board & scheduler]
  API --> MEM[SOUL / three-tier memory]
  API --> VM[Live VM takeover]
  CHAT --> ADAPTER[Muse · MCP · OpenAI-compatible]
  TASK --> ADAPTER
  MEM --> ADAPTER
  API --> DB[(SQLite)]
```

One container, one port (`8910`), one SQLite file. The built-in adapter layer connects Muse, MCP, and OpenAI-compatible models.

---

## Screenshots

| Live VM Split-Screen Takeover | Group Chat & Three-Tier Memory |
| --- | --- |
| ![Live VM split-screen](docs/screenshots/vm-live-split.jpg) | ![Group chat and memory](docs/screenshots/group-chat-memory.jpg) |
| **Agent Fleet & Quota Center** | **Native SOUL File Editor** |
| ![Agent fleet](docs/screenshots/agent-fleet.png) | ![Native SOUL editor](docs/screenshots/vm-soul-editor.png) |

---

## Documentation & License

- [Full Feature Guide (English)](docs/guide/features_en.md) · [完整功能详解 (中文)](docs/guide/features.md)
- [Documentation Index](docs/README.md) · [SOUL Role Template](docs/群友-SOUL模板.md)
- [CHANGELOG.md](CHANGELOG.md) · [CONTRIBUTING.md](CONTRIBUTING.md) · [SECURITY.md](SECURITY.md)
- Released under the [MIT License](LICENSE).

---

<p align="center">Recognized by <a href="https://linux.do">Linux.do Community</a> · <a href="https://linux.do/t/topic/2947924">Discussion</a></p>
