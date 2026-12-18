import { t as i18nText } from '@/i18n'
// API 层：Noise 实时推送 / 休眠 VM 唤醒 / 云端会话管理（挂载点：CloudSessionsModal.vue、RealtimeStreamIndicator.vue）
import { ApiError, apiRequest, getStoredToken } from './client'

export type RealtimeTopic = 'activity' | 'computer' | 'fs' | 'tasks'
export type SessionAction = 'pin' | 'unpin' | 'archive' | 'unarchive' | 'delete' | 'rename'
export type StreamStatus = 'idle' | 'connecting' | 'open' | 'reconnecting' | 'closed'

export interface CloudSession {
  id: string
  title: string
  channel: string
  pinned: boolean
  archived: boolean
  is_primary: boolean
  is_thread: boolean
  created_at_ms: number | null
  updated_at_ms: number | null
  created_at: string
  updated_at: string
}

export interface CloudSessionsPage {
  agent_id: number
  sessions: CloudSession[]
  total: number
}

export interface WakeResult {
  agent_id: number
  vm_id: string
  status: string
  awake: boolean
  retryable: boolean
  detail: string
}

export interface SessionActionResult {
  agent_id: number
  session_id: string
  action: SessionAction
  title: string | null
  ok: boolean
}

export interface PokeResult {
  agent_id: number
  session_id: string | null
  poked: boolean
}

export interface RealtimeEvent {
  seq: number
  topic: string
  kind: string
  received_at: string
  data: Record<string, unknown>
}

export type RealtimeFrame =
  | { type: 'open'; topic: string; topics?: string[]; max_seconds: number }
  | ({ type: 'event' } & RealtimeEvent)
  | { type: 'closed'; topic: string; topics?: string[]; reason: string; reconnect_after_ms: number }
  | { type: 'error'; detail: string }

export interface RealtimeStreamOptions {
  topic?: RealtimeTopic
  topics?: RealtimeTopic[]
  onEvent?: (event: RealtimeEvent) => void
  onStatus?: (status: StreamStatus) => void
  onError?: (message: string) => void
  maxReconnects?: number
  reconnectDelayMs?: number
}

export interface RealtimeStreamHandle {
  close: () => void
  isClosed: () => boolean
}

export function fetchCloudSessions(agentId: number): Promise<CloudSessionsPage> {
  return apiRequest<CloudSessionsPage>(`/api/agents/${agentId}/cloud-sessions`)
}

export function formatSessionTime(iso: string): string {
  if (!iso) return '—'
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return '—'
  const diff = Date.now() - date.getTime()
  if (diff < 60_000) return i18nText("settings.0067")
  if (diff < 3_600_000) return i18nText("settings.0068", { "0": Math.floor(diff / 60_000) })
  if (diff < 86_400_000) return i18nText("settings.0069", { "0": Math.floor(diff / 3_600_000) })
  if (diff < 7 * 86_400_000) return i18nText("settings.0070", { "0": Math.floor(diff / 86_400_000) })
  return date.toLocaleDateString('zh-CN')
}

export function channelLabel(session: CloudSession): string {
  const channel = session.channel.toLowerCase()
  if (session.is_primary || channel === 'primary' || channel === 'main') return i18nText("settings.0071")
  if (channel.includes('whatsapp')) return 'WhatsApp'
  if (session.is_thread || channel === 'side_chat' || channel.includes('thread')) return i18nText("settings.0072")
  return channel ? channel.replace(/_/g, ' ') : i18nText("settings.0073")
}

export function wakeAgentVm(agentId: number, retryCount = 0): Promise<WakeResult> {
  return apiRequest<WakeResult>(`/api/agents/${agentId}/vm/wake`, {
    method: 'POST',
    body: JSON.stringify({ retry_count: retryCount }),
  })
}

export function runCloudSessionAction(
  agentId: number,
  sessionId: string,
  action: SessionAction,
  title?: string,
): Promise<SessionActionResult> {
  return apiRequest<SessionActionResult>(
    `/api/agents/${agentId}/cloud-sessions/${encodeURIComponent(sessionId)}/action`,
    { method: 'POST', body: JSON.stringify({ action, title: title ?? null }) },
  )
}

export function pokeCloudSession(agentId: number, sessionId?: string): Promise<PokeResult> {
  return apiRequest<PokeResult>(`/api/agents/${agentId}/cloud-sessions/poke`, {
    method: 'POST',
    body: JSON.stringify({ session_id: sessionId ?? null }),
  })
}

function parseFrames(chunk: string): RealtimeFrame[] {
  const frames: RealtimeFrame[] = []
  for (const line of chunk.split('\n')) {
    const text = line.trim()
    if (!text.startsWith('data:')) continue
    try {
      frames.push(JSON.parse(text.slice(5).trim()) as RealtimeFrame)
    } catch {
      /* Ignore unparseable heartbeat/debug frames and keep the connection alive. */
    }
  }
  return frames
}

function errorMessage(error: unknown): string {
  if (error instanceof ApiError) return error.message
  if (error instanceof Error && error.name === 'AbortError') return i18nText("settings.0075")
  return i18nText("settings.0076")
}

/**
 * 打开一条可自愈的 SSE 流。EventSource 无法携带 Authorization 头，
 * 因此用 fetch + ReadableStream 手工解析 `data:` 帧；close() 会 abort 请求并终止重连。
 */
export function openAgentRealtimeStream(
  agentId: number,
  options: RealtimeStreamOptions = {},
): RealtimeStreamHandle {
  const topics: RealtimeTopic[] = options.topics?.length
    ? options.topics
    : [options.topic ?? 'activity']
  const query = encodeURIComponent(topics.join(','))
  const maxReconnects = options.maxReconnects ?? 5
  const baseDelay = options.reconnectDelayMs ?? 1500
  const controller = new AbortController()
  let closed = false
  let attempt = 0
  let throttled = 0

  const status = (value: StreamStatus): void => {
    if (!closed) options.onStatus?.(value)
  }

  function close(): void {
    if (closed) return
    closed = true
    controller.abort()
    options.onStatus?.('closed')
  }

  function sleep(ms: number): Promise<void> {
    return new Promise((resolve) => {
      if (closed) return resolve()
      const timer = window.setTimeout(done, Math.min(ms, 30000))
      function done() {
        window.clearTimeout(timer)
        controller.signal.removeEventListener('abort', done)
        resolve()
      }
      controller.signal.addEventListener('abort', done, { once: true })
    })
  }

  async function consume(): Promise<number> {
    const headers: Record<string, string> = { Accept: 'text/event-stream' }
    const token = getStoredToken()
    if (token) headers.Authorization = `Bearer ${token}`
    const response = await fetch(`/api/agents/${agentId}/realtime-stream?topic=${query}`, {
      headers,
      signal: controller.signal,
      cache: 'no-store',
    })
    if (response.status === 429) {
      throw new ApiError(i18nText("settings.0077", { "0": response.status }), 429)
    }
    if (response.status === 401) throw new ApiError(i18nText("settings.0063"), 401)
    if (!response.ok) throw new ApiError(i18nText("settings.0078", { "0": response.status }), response.status)
    if (!response.body) throw new ApiError(i18nText("settings.0079"), 0)

    const reader = response.body.getReader()
    const decoder = new TextDecoder()
    let buffer = ''
    let reconnectAfter = baseDelay
    try {
      for (;;) {
        const { value, done } = await reader.read()
        if (done) break
        buffer += decoder.decode(value, { stream: true })
        let cut = buffer.indexOf('\n\n')
        while (cut >= 0) {
          for (const frame of parseFrames(buffer.slice(0, cut))) {
            if (frame.type === 'open') {
              attempt = 0
              status('open')
            } else if (frame.type === 'event') {
              options.onEvent?.(frame)
            } else if (frame.type === 'error') {
              options.onError?.(frame.detail)
            } else if (frame.type === 'closed') {
              reconnectAfter = frame.reconnect_after_ms || baseDelay
            }
          }
          buffer = buffer.slice(cut + 2)
          cut = buffer.indexOf('\n\n')
        }
      }
    } finally {
      reader.releaseLock()
    }
    return reconnectAfter
  }

  async function run(): Promise<void> {
    while (!closed) {
      status(attempt || throttled ? 'reconnecting' : 'connecting')
      try {
        const delay = await consume()
        if (closed) return
        attempt = 0
        throttled = 0
        await sleep(delay)
      } catch (error) {
        if (closed) return
        const status429 = error instanceof ApiError && error.status === 429
        if (error instanceof ApiError && error.status === 401) {
          options.onError?.(errorMessage(error))
          return close()
        }
        options.onError?.(errorMessage(error))
        throttled = status429 ? throttled + 1 : 0
        if (!status429) attempt += 1
        if (throttled >= 4 || attempt > maxReconnects) return close()
        await sleep(status429 ? 4000 * 2 ** (throttled - 1) : baseDelay * 2 ** (attempt - 1))
      }
    }
  }

  void run()

  return {
    close,
    isClosed: () => closed,
  }
}
