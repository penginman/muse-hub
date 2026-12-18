/**
 * Per-channel composer drafts persisted in localStorage, so unsent text
 * survives channel switches, view switches and page refreshes. A draft is
 * removed once it is empty (sent or cleared by the user).
 */
export const COMPOSER_DRAFTS_KEY = 'muse-hub:composer-drafts:v1'
const MAX_DRAFT_CHARS = 20000
const MAX_CHANNELS = 50

export function loadComposerDrafts(
  storage: Pick<Storage, 'getItem'> | null = safeStorage(),
): Record<number, string> {
  if (!storage) return {}
  try {
    const raw = storage.getItem(COMPOSER_DRAFTS_KEY)
    if (!raw) return {}
    const parsed = JSON.parse(raw) as Record<string, unknown>
    const drafts: Record<number, string> = {}
    for (const [key, value] of Object.entries(parsed)) {
      const channelId = Number(key)
      if (Number.isInteger(channelId) && channelId > 0 && typeof value === 'string' && value) {
        drafts[channelId] = value.slice(0, MAX_DRAFT_CHARS)
      }
    }
    return drafts
  } catch {
    return {}
  }
}

export function saveComposerDrafts(
  drafts: Record<number, string>,
  storage: Pick<Storage, 'setItem' | 'removeItem'> | null = safeStorage(),
): void {
  if (!storage) return
  try {
    const entries = Object.entries(drafts)
      .filter(([, value]) => typeof value === 'string' && value.length > 0)
      .slice(-MAX_CHANNELS)
      .map(([key, value]) => [key, value.slice(0, MAX_DRAFT_CHARS)])
    if (entries.length === 0) storage.removeItem(COMPOSER_DRAFTS_KEY)
    else storage.setItem(COMPOSER_DRAFTS_KEY, JSON.stringify(Object.fromEntries(entries)))
  } catch {
    // Storage full or unavailable: drafts simply stay in memory.
  }
}

function safeStorage(): Storage | null {
  try {
    return typeof localStorage === 'undefined' ? null : localStorage
  } catch {
    return null
  }
}
