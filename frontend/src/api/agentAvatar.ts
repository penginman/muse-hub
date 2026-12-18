import { apiRequest, getStoredToken } from './client'

/**
 * Hub custom avatar contract (aligned with backend):
 *   AgentOut.hub_avatar_url / ChannelMemberOut.hub_avatar_url: string | null
 *     Custom avatar wins over the Muse native avatar; null = native.
 *     Relative /api/... URLs are fetched with the admin bearer token.
 *   POST   /api/agents/{id}/hub-avatar   multipart file upload (admin)
 *   DELETE /api/agents/{id}/hub-avatar   reset to native (admin)
 *   Broadcast: agent.updated {id, hub_avatar_url}
 */
export function extractHubAvatarUrl(payload: unknown): string | null {
  const raw = payload as { hub_avatar_url?: unknown; agent?: { hub_avatar_url?: unknown } } | null
  const value = raw?.hub_avatar_url ?? raw?.agent?.hub_avatar_url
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
  const payload = await apiRequest<unknown>(`/api/agents/${agentId}/hub-avatar`, {
    method: 'POST',
    body: form,
  })
  return extractHubAvatarUrl(payload)
}

export async function resetHubAvatar(agentId: number): Promise<void> {
  await apiRequest<unknown>(`/api/agents/${agentId}/hub-avatar`, { method: 'DELETE' })
}
