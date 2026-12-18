import { apiRequest } from './client'

export interface AdminMentionItem {
  messageId: number
  senderName: string
  summary: string
  createdAt: string
  read: boolean
}

export interface AdminMentionsResult {
  items: AdminMentionItem[]
  unreadCount: number
}

type Raw = Record<string, unknown>

function normalizeItem(raw: Raw): AdminMentionItem | null {
  const messageId = Number(raw.message_id ?? raw.id)
  if (!Number.isFinite(messageId) || messageId <= 0) return null
  return {
    messageId,
    senderName: String(raw.sender_name ?? raw.sender_handle ?? raw.sender ?? ''),
    summary: String(raw.summary ?? raw.content ?? raw.excerpt ?? ''),
    createdAt: String(raw.created_at ?? ''),
    read: Boolean(raw.read ?? raw.is_read ?? raw.read_at),
  }
}

export function normalizeAdminMentions(payload: unknown): AdminMentionsResult {
  const rawItems = Array.isArray(payload)
    ? payload
    : Array.isArray((payload as Raw)?.items)
      ? ((payload as Raw).items as unknown[])
      : []
  const items = rawItems
    .filter((item): item is Raw => Boolean(item) && typeof item === 'object')
    .map(normalizeItem)
    .filter((item): item is AdminMentionItem => item !== null)
  const rawUnread = Number((payload as Raw)?.unread_count ?? (payload as Raw)?.unread)
  return {
    items,
    unreadCount: Number.isFinite(rawUnread) ? rawUnread : items.filter((item) => !item.read).length,
  }
}

/**
 * Contract:
 *   GET  /api/channels/{channel_id}/mentions/me       -> {items, unread_count}
 *   POST /api/channels/{channel_id}/mentions/me/read  {message_id}
 *   POST /api/channels/{channel_id}/mentions/me/read-all
 */
export const mentionApi = {
  listMine: async (channelId: number): Promise<AdminMentionsResult> =>
    normalizeAdminMentions(await apiRequest<unknown>(`/api/channels/${channelId}/mentions/me`)),
  markRead: (channelId: number, messageId: number) =>
    apiRequest<unknown>(`/api/channels/${channelId}/mentions/me/read`, {
      method: 'POST',
      body: JSON.stringify({ message_id: messageId }),
    }),
  markAllRead: (channelId: number) =>
    apiRequest<unknown>(`/api/channels/${channelId}/mentions/me/read-all`, { method: 'POST' }),
}
