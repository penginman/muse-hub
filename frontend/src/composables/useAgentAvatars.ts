import { avatarThumbnail, avatarVideo, nativeProfile, type AvatarState } from '@/api/voiceAvatarDiag'
import { fetchHubAvatarBlob } from '@/api/agentAvatar'

const cache = new Map<number, AvatarState>()
const inFlight = new Map<number, Promise<AvatarState | null>>()
const thumbnailCache = new Map<string, Promise<Blob>>()
const videoCache = new Map<string, Promise<Blob>>()
const STORAGE_PREFIX = 'muse-avatar-profile-v1:'
const STORAGE_TTL_MS = 5 * 60 * 1000

function readStoredAvatar(agentId: number): AvatarState | null {
  if (typeof sessionStorage === 'undefined') return null
  try {
    const raw = sessionStorage.getItem(`${STORAGE_PREFIX}${agentId}`)
    if (!raw) return null
    const parsed = JSON.parse(raw) as { exp?: number; data?: AvatarState }
    if (!parsed?.data || !parsed.exp || Date.now() >= parsed.exp) {
      sessionStorage.removeItem(`${STORAGE_PREFIX}${agentId}`)
      return null
    }
    return parsed.data
  } catch {
    return null
  }
}

function writeStoredAvatar(agentId: number, data: AvatarState): void {
  if (typeof sessionStorage === 'undefined') return
  try {
    sessionStorage.setItem(`${STORAGE_PREFIX}${agentId}`, JSON.stringify({ exp: Date.now() + STORAGE_TTL_MS, data }))
  } catch {
    // ignore storage quota errors
  }
}

function loadSharedMedia(
  cache: Map<string, Promise<Blob>>,
  key: string,
  loader: () => Promise<Blob>,
): Promise<Blob> {
  const existing = cache.get(key)
  if (existing) return existing
  const pending = loader().catch((error) => {
    cache.delete(key)
    throw error
  })
  cache.set(key, pending)
  return pending
}

function mediaKey(agentId: number, path: string): string {
  return `${agentId}:${path}`
}

/** Share avatar blobs across every message/list avatar that shows the same asset. */
export function loadAvatarThumbnail(agentId: number, path: string): Promise<Blob> {
  return loadSharedMedia(thumbnailCache, mediaKey(agentId, path), () =>
    avatarThumbnail(agentId, path),
  )
}

export function loadAvatarVideo(agentId: number, path: string): Promise<Blob> {
  return loadSharedMedia(videoCache, mediaKey(agentId, path), () =>
    avatarVideo(agentId, path),
  )
}

/** One native-profile read per agent is shared by the list and the chat feed. */
export function loadAgentAvatar(agentId: number): Promise<AvatarState | null> {
  const cached = cache.get(agentId)
  if (cached) return Promise.resolve(cached)
  const stored = readStoredAvatar(agentId)
  if (stored) {
    cache.set(agentId, stored)
    return Promise.resolve(stored)
  }
  const existing = inFlight.get(agentId)
  if (existing) return existing
  const pending = nativeProfile(agentId)
    .then((bundle) => {
      cache.set(agentId, bundle.avatar)
      writeStoredAvatar(agentId, bundle.avatar)
      return bundle.avatar
    })
    .catch(() => null)
    .finally(() => inFlight.delete(agentId))
  inFlight.set(agentId, pending)
  return pending
}

export function clearAgentAvatarCache(): void {
  cache.clear()
  inFlight.clear()
  thumbnailCache.clear()
  videoCache.clear()
  if (typeof sessionStorage !== 'undefined') {
    for (let i = sessionStorage.length - 1; i >= 0; i -= 1) {
      const key = sessionStorage.key(i)
      if (key?.startsWith(STORAGE_PREFIX)) sessionStorage.removeItem(key)
    }
  }
}


const hubAvatarCache = new Map<string, Promise<string>>()

/** Shared blob URL for a Hub custom avatar, keyed by agent + source URL. */
export function loadHubAvatarUrl(agentId: number, url: string): Promise<string> {
  const key = `${agentId}:${url}`
  const existing = hubAvatarCache.get(key)
  if (existing) return existing
  const pending = fetchHubAvatarBlob(url)
    .then((blob) => URL.createObjectURL(blob))
    .catch((error) => {
      hubAvatarCache.delete(key)
      throw error
    })
  hubAvatarCache.set(key, pending)
  return pending
}
