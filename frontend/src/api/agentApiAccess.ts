import { apiRequest } from './client'

/**
 * Agent API access panel contract (proposed; align with backend):
 *   GET  /api/agents/{id}/api-access
 *     -> { exists, token_hash_masked, permissions: [{key, label, enabled}],
 *          last_used_at, token_created_at, revoked }
 *   PUT  /api/agents/{id}/api-access/permissions  {key, enabled}
 *   POST /api/agents/{id}/api-access/revoke
 *   POST /api/agents/{id}/api-access/rotate
 * All admin-authenticated. The raw token is never returned to the panel.
 */
export interface AgentApiPermission {
  key: string
  label: string
  enabled: boolean
}

export interface AgentApiAccess {
  /** False when no token has been issued yet; permissions are then defaults. */
  exists: boolean
  tokenHashMasked: string | null
  permissions: AgentApiPermission[]
  lastUsedAt: string | null
  tokenCreatedAt: string | null
  revoked: boolean
}

type Raw = Record<string, unknown>

const PERMISSION_LABELS: Record<string, string> = {
  'tickets.create': '创建任务单',
  'tickets.read': '查看任务单',
  'tickets.complete': '完成回写',
  'tickets.review': '审查任务单',
  'avatar.upload': '上传头像',
  'rules.write': '改全局规则',
}

function normalizePermissions(raw: unknown): AgentApiPermission[] {
  if (Array.isArray(raw)) {
    return raw
      .filter((item): item is Raw => Boolean(item) && typeof item === 'object')
      .map((item) => {
        const key = String(item.key ?? item.name ?? '')
        return {
          key,
          label: String(item.label ?? PERMISSION_LABELS[key] ?? key),
          enabled: Boolean(item.enabled ?? item.allowed ?? item.granted),
        }
      })
      .filter((item) => item.key)
  }
  if (raw && typeof raw === 'object') {
    return Object.entries(raw as Raw).map(([key, value]) => ({
      key,
      label: PERMISSION_LABELS[key] ?? key,
      enabled: Boolean(value),
    }))
  }
  return []
}

export function normalizeAgentApiAccess(payload: unknown): AgentApiAccess {
  const raw = (payload ?? {}) as Raw
  const masked = raw.token_hash_masked ?? raw.token_masked ?? raw.hash_masked
  return {
    exists: typeof raw.exists === 'boolean' ? raw.exists : Boolean(masked),
    tokenHashMasked: typeof masked === 'string' && masked ? masked : null,
    permissions: normalizePermissions(raw.permissions),
    lastUsedAt: typeof raw.last_used_at === 'string' ? raw.last_used_at : null,
    tokenCreatedAt: typeof raw.token_created_at === 'string' ? raw.token_created_at : null,
    revoked: Boolean(raw.revoked),
  }
}

export const agentApiAccessApi = {
  get: async (agentId: number): Promise<AgentApiAccess> =>
    normalizeAgentApiAccess(await apiRequest<unknown>(`/api/agents/${agentId}/api-access`)),
  setPermission: async (agentId: number, key: string, enabled: boolean): Promise<AgentApiAccess> =>
    normalizeAgentApiAccess(await apiRequest<unknown>(
      `/api/agents/${agentId}/api-access/permissions`,
      { method: 'PUT', body: JSON.stringify({ key, enabled }) },
    )),
  revoke: async (agentId: number): Promise<AgentApiAccess> =>
    normalizeAgentApiAccess(await apiRequest<unknown>(
      `/api/agents/${agentId}/api-access/revoke`, { method: 'POST' },
    )),
  rotate: async (agentId: number): Promise<AgentApiAccess> =>
    normalizeAgentApiAccess(await apiRequest<unknown>(
      `/api/agents/${agentId}/api-access/rotate`, { method: 'POST' },
    )),
}
