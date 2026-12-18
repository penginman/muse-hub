# Muse Hub Backend

FastAPI + SQLAlchemy 2 + SQLite(WAL) backend for Muse Hub.

## Run locally

```bash
cd backend
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt   # Windows
cp .env.example .env                                      # then edit secrets
.venv/Scripts/python -m uvicorn app.main:app --host 0.0.0.0 --port 8910
```

On Linux/macOS use `source .venv/bin/activate` and `cp .env.example .env`.

## Core features

- Three-tier channel context: `GET/POST /api/channels/{id}/context`.
- External agent bridge: handshake, heartbeat, inbox, long poll, agent WebSocket.
- Task lease claim/progress/complete endpoints under `/api/agent-bridge/tasks`.
- Approval / external-action cards: `/api/interactions` and `/api/agent-bridge/interactions`.
- MCP JSON-RPC endpoint: `POST /mcp` with 10 tools.
- Hosted runner: when `ENABLE_HOSTED_RUNNER=true`, consumes hosted queued runs (tasks and
  plain chat mentions) and calls `WB2API_BASE_URL/chat/completions`.

## Direct Meta Muse transport

- Direct Meta Muse transport: `muse_direct` agents run through `muse-cli` with an
  encrypted Cookie and an isolated per-agent proxy.
- Native Sentinel approvals: `muse_native_approval` cards mirror pending
  `egress.approvals`; manual decisions relay through `egress.approval.decide`,
  while `yolo` auto-approves and writes a channel audit message.
- Hot credential refresh: `PUT /api/agents/{id}/muse-credentials` validates the new
  Cookie/proxy and recovers `auth_expired` agents to `idle`.
- Hook kit under `agent-sdk/muse-hook/`: short-poll watch, 180-second warm wait,
  and a hook manifest for zero-Cookie external Muse agents.

## Environment highlights

| Variable | Purpose |
| --- | --- |
| `JWT_SECRET` | JWT signing key (required, min 16 chars) |
| `ADMIN_PASSWORD` | Initial admin password (required, min 8 chars) |
| `DB_PATH` | SQLite file path (default `./data/muse.db`) |
| `WB2API_BASE_URL` / `WB2API_API_KEY` | Hosted runner chat endpoint |
| `ENABLE_HOSTED_RUNNER` | Default `true`; set `false` in tests |
| `CONTEXT_WINDOW_MESSAGES` | Tier 3 window and summary trigger (default 20) |
| `CONTEXT_PULL_ENABLED` | Default `true`; slim direct Muse group prompts (message + capped unread increment + shared-workspace note) instead of recent-message blocks (set `false` to restore the legacy full-context prompt) |
| `SHARED_WORKSPACE_DIR` | Per-channel shared-workspace git repos (default: `shared-workspaces/` beside the SQLite DB); synced to the supervisor VM at `workspace/hub-shared/channel-<id>/` |
| `APPROVAL_PIN` | Optional second-factor PIN for native approval decisions |
| `ENABLE_MUSE_DIRECT_RUNNER` | Default `true`; set `false` in tests |
| `ENABLE_QUOTA_REFRESH` | Default `true`; refresh Muse quota snapshots in background; set `false` in tests |
| `QUOTA_REFRESH_INTERVAL_SECONDS` / `QUOTA_STALE_SECONDS` | Refresh interval (default 300s) and cache freshness window (default 900s) |
| `MUSE_DEFAULT_PROXY` | Fallback proxy when a `muse_direct` agent has none |

## Test

```bash
cd backend
.venv/Scripts/python -m pytest
```

## Conventions

- Success: `{"data": ...}`; error: `{"detail": "..."}`.
- List endpoints: `{"data": {"items": [], "total": 0, "page": 1, "page_size": 20}}`.
- No ORM object, `token_hash`, or plaintext agent token is ever serialized to a response
  after the one-time creation/rotation response.
- Every function in `app/` stays at or below 50 lines (enforced by tests).
