import { apiRequest } from './client'

/**
 * Global-rules editor adapter.
 *
 * PROVISIONAL — task #19 waits for the backend contract from task #18.
 * Keep every endpoint/field assumption in this file so aligning with the
 * published contract is a one-file change; do not merge before that check.
 * Assumed shape:
 *   GET /api/rules/global -> { content, updated_at, updated_by, version }
 *   PUT /api/rules/global { content } -> same
 */
export interface GlobalRules {
  content: string
  updatedAt: string | null
  updatedBy: string | null
  version: string | null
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
    version: text(raw.version) ?? text(raw.fingerprint),
  }
}

export const rulesApi = {
  getGlobal: async (): Promise<GlobalRules> =>
    normalizeGlobalRules(await apiRequest<unknown>('/api/rules/global')),
  saveGlobal: async (content: string): Promise<GlobalRules> =>
    normalizeGlobalRules(
      await apiRequest<unknown>('/api/rules/global', {
        method: 'PUT',
        body: JSON.stringify({ content }),
      }),
      content,
    ),
}
