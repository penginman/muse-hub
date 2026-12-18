import { apiRequest, getStoredToken } from './client'

/**
 * Hub custom avatar contract (aligned with backend):
 *   AgentOut.custom_avatar_url / ChannelMemberOut.custom_avatar_url: string | null
 *     Custom avatar wins over the Muse native avatar; null = native.
 *     Relative /api/... URLs are fetched with the admin bearer token.
 *   POST   /api/agents/{id}/custom-avatar   multipart file upload (admin)
 *   DELETE /api/agents/{id}/custom-avatar   reset to native (admin)
 *   Broadcast: agent.updated {id, custom_avatar_url}
 */
export function extractHubAvatarUrl(payload: unknown): string | null {
  const raw = payload as {
    custom_avatar_url?: unknown
    hub_avatar_url?: unknown
    agent?: { custom_avatar_url?: unknown; hub_avatar_url?: unknown }
  } | null
  const value = raw?.custom_avatar_url ?? raw?.hub_avatar_url
    ?? raw?.agent?.custom_avatar_url ?? raw?.agent?.hub_avatar_url
  return typeof value === 'string' && value ? value : null
}

export async function fetchHubAvatarBlob(url: string): Promise<Blob> {
  const headers: Record<string, string> = {}
  if (url.startsWith('/api/')) headers.Authorization = `Bearer ${getStoredToken()}`
  const res = await fetch(url, { headers })
  if (!res.ok) throw new Error(`hub avatar ${res.status}`)
  return res.blob()
}

export async function uploadHubAvatar(agentId: number, file: File): Promise<string | null> {
  const form = new FormData()
  form.append('file', file)
  const payload = await apiRequest<unknown>(`/api/agents/${agentId}/custom-avatar`, {
    method: 'POST',
    body: form,
  })
  return extractHubAvatarUrl(payload)
}

export async function resetHubAvatar(agentId: number): Promise<void> {
  await apiRequest<unknown>(`/api/agents/${agentId}/custom-avatar`, { method: 'DELETE' })
}
