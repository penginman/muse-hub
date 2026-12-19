import { ref } from 'vue'
import { authApi } from './auth'

/**
 * Shared short-lived download ticket so media/download URLs never carry the
 * long-lived access token. The backend issues purpose-scoped tickets
 * (POST /api/auth/ticket {purpose:'download'}); one ticket is cached and
 * reused until shortly before it expires.
 *
 * `withDownloadTicket` reads the reactive `downloadTicket` ref, so calling it
 * during render/computed re-renders with a signed URL once the first ticket
 * arrives. There is deliberately no auto-refresh timer: refreshing would
 * rewrite every rendered <img>/<video> src and restart playback. An expired
 * ticket is replaced on the next render, hover/focus prefetch
 * (`ensureDownloadTicket`), or explicit retry (`refreshDownloadTicket`).
 */
export const downloadTicket = ref('')

let expiresAtMs = 0
let inflight: Promise<string> | null = null

const EXPIRY_BUFFER_MS = 10_000

function ticketUsable(): boolean {
  return Boolean(downloadTicket.value) && Date.now() < expiresAtMs - EXPIRY_BUFFER_MS
}

export async function ensureDownloadTicket(): Promise<string> {
  if (ticketUsable()) return downloadTicket.value
  if (inflight) return inflight
  inflight = (async () => {
    try {
      const res = await authApi.createTicket('download')
      if (res?.ticket) {
        downloadTicket.value = res.ticket
        const ttlMs = Math.max(5, res.expires_in_seconds || 60) * 1000
        expiresAtMs = Date.now() + ttlMs
        return res.ticket
      }
      return ''
    } catch {
      // No ticket (backend down / session expired): URLs stay unsigned and
      // the next render or prefetch retries. Never fall back to the token.
      return ''
    } finally {
      inflight = null
    }
  })()
  return inflight
}

/** Force a fresh ticket, e.g. after a media load failed with an expired one. */
export async function refreshDownloadTicket(): Promise<string> {
  expiresAtMs = 0
  downloadTicket.value = ''
  return ensureDownloadTicket()
}

/** Append/replace the ticket param, stripping any legacy token param. */
export function appendTicket(url: string, ticket: string): string {
  const [base, hash = ''] = url.split('#', 2)
  const [path, query = ''] = base.split('?', 2)
  const params = new URLSearchParams(query)
  params.delete('token')
  if (ticket) params.set('ticket', ticket)
  else params.delete('ticket')
  const qs = params.toString()
  return `${path}${qs ? `?${qs}` : ''}${hash ? `#${hash}` : ''}`
}

const INTERNAL_MEDIA_PREFIXES = ['/api/media/', '/api/agents/', '/api/channels/']

/**
 * Sign an internal media/download URL with the cached ticket. External URLs
 * and URLs the backend already signed are returned untouched (a legacy
 * token param is still stripped). When no usable ticket is cached yet, a
 * fetch is kicked off and the unsigned URL is returned for now; the ref
 * update re-renders callers that read it during render.
 */
export function withDownloadTicket(url: string): string {
  if (!url || !INTERNAL_MEDIA_PREFIXES.some((prefix) => url.startsWith(prefix))) return url
  if (/[?&]ticket=/.test(url)) return appendTicket(url, new URLSearchParams(url.split('?')[1] ?? '').get('ticket') ?? '')
  const ticket = downloadTicket.value
  if (!ticketUsable()) {
    void ensureDownloadTicket()
    return ticket ? appendTicket(url, ticket) : appendTicket(url, '')
  }
  return appendTicket(url, ticket)
}

/** Test helper: clear the cached ticket between cases. */
export function resetDownloadTicket(): void {
  downloadTicket.value = ''
  expiresAtMs = 0
  inflight = null
}
