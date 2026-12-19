import { apiRequest } from './client'

/**
 * Global-rules editor adapter.
 *
 * Contract (task #18, aligned):
 *   GET /api/rules/global -> { content, updated_at, updated_by, version }
 *     (unset: content "", version 0)
 *   PUT /api/rules/global { content, version } -> same shape, version bumped;
 *     stale version -> 409, caller keeps the draft and prompts a refresh.
 */
export interface GlobalRules {
  content: string
  updatedAt: string | null
  updatedBy: string | null
  version: number
}

type Raw = Record<string, unknown>

function text(value: unknown): string | null {
  return typeof value === 'string' && value ? value : null
}

export function normalizeGlobalRules(payload: unknown, fallbackContent = ''): GlobalRules {
  const raw = (payload ?? {}) as Raw
  const content = raw.content ?? raw.rules ?? raw.text
  return {
    content: typeof content === 'string' ? content : fallbackContent,
    updatedAt: text(raw.updated_at),
    updatedBy: text(raw.updated_by) ?? text(raw.updated_by_name) ?? text(raw.updated_by_handle),
    version: typeof raw.version === 'number' ? raw.version : 0,
  }
}

export const rulesApi = {
  getGlobal: async (): Promise<GlobalRules> =>
    normalizeGlobalRules(await apiRequest<unknown>('/api/rules/global')),
  saveGlobal: async (content: string, version: number): Promise<GlobalRules> =>
    normalizeGlobalRules(
      await apiRequest<unknown>('/api/rules/global', {
        method: 'PUT',
        body: JSON.stringify({ content, version }),
      }),
      content,
    ),
}
