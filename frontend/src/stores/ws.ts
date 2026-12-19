import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import { authApi } from '@/api/auth'

export interface WsChannelEvent {
  channel_id: number
  kind: string
  payload: Record<string, unknown>
  // Per-channel monotonic broadcast seq + process epoch (#31). Optional so
  // older servers without seq still deliver events.
  seq?: number
  epoch?: string
}

interface ChannelCursor {
  seq: number
  epoch: string
}

/**
 * Connection state machine for the realtime socket:
 * idle -> connecting -> open <-> resyncing
 *                    \-> reconnecting -> connecting -> open
 *         offline (browser reports no network) -> reconnecting on `online`
 *         closed (auth rejected / explicit disconnect, no auto-retry)
 */
export type WsConnectionState =
  | 'idle'
  | 'connecting'
  | 'open'
  | 'resyncing'
  | 'reconnecting'
  | 'offline'
  | 'closed'

type EventListener = (ev: WsChannelEvent) => void
type ResyncListener = (channelId: number) => void

export const useWsStore = defineStore('ws', () => {
  const state = ref<WsConnectionState>('idle')
  const connected = computed(() => state.value === 'open' || state.value === 'resyncing')
  // Delayed banner flag: only surfaces after 2.5s disconnected so brief
  // blips do not flash the offline banner.
  const reconnecting = ref(false)
  /** Channels whose event stream has a known gap and needs reconciliation. */
  const resyncRequiredChannels = ref<number[]>([])
  let socket: WebSocket | null = null
  let reconnectTimer: number | null = null
  let pingTimer: number | null = null
  let backoffMs = 1000
  let activeToken = ''
  const subscribedChannels = new Set<number>()
  // Last applied broadcast seq per channel; sent on (re)subscribe so the
  // server replays exactly the gap, or answers resync_required.
  const cursors = new Map<number, ChannelCursor>()
  const gapResyncPending = new Set<number>()
  const listeners = new Set<EventListener>()
  const reconnectListeners = new Set<() => void>()
  const resyncListeners = new Set<ResyncListener>()
  let hasConnectedOnce = false
  let listenersBound = false
  let reconnectNoticeTimer: number | null = null

  function clearReconnectNotice() {
    if (reconnectNoticeTimer !== null) {
      window.clearTimeout(reconnectNoticeTimer)
      reconnectNoticeTimer = null
    }
    reconnecting.value = false
  }

  function scheduleReconnectNotice() {
    if (!hasConnectedOnce || connected.value || reconnectNoticeTimer !== null) return
    reconnectNoticeTimer = window.setTimeout(() => {
      reconnectNoticeTimer = null
      reconnecting.value = hasConnectedOnce && !connected.value
    }, 2500)
  }

  function reconnectNow() {
    if (!activeToken || connected.value) return
    if (socket && socket.readyState === WebSocket.CONNECTING) return
    backoffMs = 1000
    clearTimers()
    void connect(activeToken)
  }

  function bindNetworkListeners() {
    if (listenersBound || typeof window === 'undefined') return
    listenersBound = true
    window.addEventListener('online', reconnectNow)
    window.addEventListener('offline', () => {
      if (activeToken && state.value !== 'closed') state.value = 'offline'
    })
    document.addEventListener('visibilitychange', () => {
      if (document.visibilityState === 'visible') reconnectNow()
    })
  }

  function onEvent(fn: EventListener): () => void {
    listeners.add(fn)
    return () => listeners.delete(fn)
  }

  function onReconnect(fn: () => void): () => void {
    reconnectListeners.add(fn)
    return () => reconnectListeners.delete(fn)
  }

  /** Fired once per channel when a seq gap or resync_required is seen. */
  function onResyncRequired(fn: ResyncListener): () => void {
    resyncListeners.add(fn)
    return () => resyncListeners.delete(fn)
  }

  function getLastSeq(channelId: number): number | undefined {
    return cursors.get(channelId)?.seq
  }

  function markResyncRequired(channelId: number) {
    if (!resyncRequiredChannels.value.includes(channelId)) {
      resyncRequiredChannels.value = [...resyncRequiredChannels.value, channelId]
      resyncListeners.forEach((fn) => fn(channelId))
    }
    if (connected.value) state.value = 'resyncing'
  }

  /** Called by the reconciler once a channel's state has been refetched. */
  function markResynced(channelId: number) {
    resyncRequiredChannels.value = resyncRequiredChannels.value.filter((id) => id !== channelId)
    if (state.value === 'resyncing' && resyncRequiredChannels.value.length === 0) {
      state.value = 'open'
    }
  }

  function sendFrame(data: Record<string, unknown>) {
    if (socket && socket.readyState === WebSocket.OPEN) {
      socket.send(JSON.stringify(data))
    }
  }

  function subscribeFrame(channelId: number): Record<string, unknown> {
    // #31 contract: subscribe carries the last applied seq + epoch so the
    // server replays exactly the gap, or answers resync_required.
    const cursor = cursors.get(channelId)
    return {
      type: 'subscribe',
      channel_id: channelId,
      ...(cursor ? { last_seq: cursor.seq, epoch: cursor.epoch } : {}),
    }
  }

  function subscribe(channelId: number) {
    subscribedChannels.add(channelId)
    sendFrame(subscribeFrame(channelId))
  }

  function syncSubscriptions(channelIds: number[]) {
    for (const id of channelIds) {
      if (!subscribedChannels.has(id)) {
        subscribe(id)
      }
    }
  }

  function clearTimers() {
    if (reconnectTimer !== null) {
      window.clearTimeout(reconnectTimer)
      reconnectTimer = null
    }
    if (pingTimer !== null) {
      window.clearInterval(pingTimer)
      pingTimer = null
    }
  }

  async function connect(token: string) {
    activeToken = token
    if (!token) return
    bindNetworkListeners()
    disconnect(false)
    state.value = hasConnectedOnce ? 'reconnecting' : 'connecting'
    let ticket = ''
    try {
      const res = await authApi.createTicket('ws')
      ticket = res?.ticket ?? ''
    } catch {
      ticket = ''
    }
    if (activeToken !== token) return
    if (!ticket) {
      // Never put the long-lived token in the WS URL: retry with backoff
      // until the ticket endpoint answers.
      state.value = hasConnectedOnce ? 'reconnecting' : 'connecting'
      const delay = backoffMs
      backoffMs = Math.min(backoffMs * 2, 30000)
      reconnectTimer = window.setTimeout(() => connect(activeToken), delay)
      scheduleReconnectNotice()
      return
    }
    const authParam = `ticket=${encodeURIComponent(ticket)}`
    const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
    const url = `${proto}//${window.location.host}/api/ws?${authParam}`
    const ws = new WebSocket(url)
    socket = ws

    ws.onopen = () => {
      if (socket !== ws) return
      clearReconnectNotice()
      state.value = resyncRequiredChannels.value.length ? 'resyncing' : 'open'
      backoffMs = 1000
      for (const chId of subscribedChannels) {
        sendFrame(subscribeFrame(chId))
      }
      if (hasConnectedOnce) reconnectListeners.forEach((fn) => fn())
      hasConnectedOnce = true
      pingTimer = window.setInterval(() => sendFrame({ type: 'ping' }), 25000)
    }

    ws.onmessage = (evt) => {
      if (socket !== ws) return
      try {
        const msg = JSON.parse(evt.data)
        if (msg?.type === 'ack' && msg.action === 'subscribe') {
          // Baseline a fresh cursor; never rewind an existing one (replay
          // frames queued before this ack already advanced it).
          const chId = Number(msg.channel_id)
          const seq = Number(msg.seq)
          if (Number.isFinite(chId) && Number.isFinite(seq) && !cursors.has(chId)) {
            cursors.set(chId, { seq, epoch: String(msg.epoch || '') })
          }
          gapResyncPending.delete(chId)
          markResynced(chId)
          return
        }
        if (msg?.type === 'resync_required') {
          // Gap fell out of the server ring buffer (or server restarted):
          // adopt the server baseline and let reconnect listeners refetch.
          const chId = Number(msg.channel_id)
          const seq = Number(msg.seq)
          if (Number.isFinite(chId) && Number.isFinite(seq)) {
            cursors.set(chId, { seq, epoch: String(msg.epoch || '') })
          }
          gapResyncPending.delete(chId)
          // Banner + workspace reconciler refetch this channel; reconnect
          // listeners keep their existing full-refresh behaviour.
          if (Number.isFinite(chId)) markResyncRequired(chId)
          reconnectListeners.forEach((fn) => fn())
          return
        }
        if (msg?.type === 'event' && msg.event?.kind) {
          const chId = Number(msg.channel_id)
          const seq = Number(msg.seq)
          const epoch = String(msg.epoch || '')
          if (Number.isFinite(seq) && seq > 0) {
            const cursor = cursors.get(chId)
            if (cursor && cursor.epoch === epoch) {
              if (seq <= cursor.seq) return // duplicate from replay overlap
              if (seq > cursor.seq + 1) {
                // Missed frames despite replay: ask the server to replay
                // from the cursor (this event is in that suffix) instead
                // of applying out of order.
                if (!gapResyncPending.has(chId)) {
                  gapResyncPending.add(chId)
                  markResyncRequired(chId)
                  subscribe(chId)
                }
                return
              }
            }
            const epochChanged = Boolean(cursor && epoch && cursor.epoch !== epoch)
            cursors.set(chId, { seq, epoch })
            if (epochChanged) reconnectListeners.forEach((fn) => fn())
          }
          const ev: WsChannelEvent = {
            channel_id: chId,
            kind: String(msg.event.kind),
            payload: (msg.event.payload || {}) as Record<string, unknown>,
            ...(Number.isFinite(seq) && seq > 0 ? { seq, epoch } : {}),
          }
          listeners.forEach((fn) => fn(ev))
        }
      } catch {
        // ignore malformed frames
      }
    }

    ws.onclose = (evt) => {
      if (socket !== ws) return
      clearTimers()
      socket = null
      if (!activeToken || evt.code === 4401 || evt.code === 4403) {
        state.value = 'closed'
        clearReconnectNotice()
        return
      }
      state.value = typeof navigator !== 'undefined' && navigator.onLine === false ? 'offline' : 'reconnecting'
      const delay = backoffMs
      backoffMs = Math.min(backoffMs * 2, 30000)
      reconnectTimer = window.setTimeout(() => connect(activeToken), delay)
      scheduleReconnectNotice()
    }
  }

  function disconnect(clearToken = true) {
    clearReconnectNotice()
    if (clearToken) {
      activeToken = ''
      subscribedChannels.clear()
      cursors.clear()
      gapResyncPending.clear()
      resyncRequiredChannels.value = []
      state.value = 'idle'
    }
    clearTimers()
    if (socket) {
      const old = socket
      socket = null
      old.close()
    }
  }

  return {
    state, connected, reconnecting, resyncRequiredChannels,
    reconnectNow, connect, disconnect, subscribe, syncSubscriptions,
    onEvent, onReconnect, onResyncRequired, getLastSeq, lastSeq: getLastSeq, markResynced,
  }
})
