import { defineStore } from 'pinia'
import { ref } from 'vue'
import { authApi } from '@/api/auth'

export interface WsChannelEvent {
  channel_id: number
  kind: string
  payload: Record<string, unknown>
}

type EventListener = (ev: WsChannelEvent) => void

export const useWsStore = defineStore('ws', () => {
  const connected = ref(false)
  const reconnecting = ref(false)
  let socket: WebSocket | null = null
  let reconnectTimer: number | null = null
  let pingTimer: number | null = null
  let backoffMs = 1000
  let activeToken = ''
  const subscribedChannels = new Set<number>()
  const listeners = new Set<EventListener>()
  const reconnectListeners = new Set<() => void>()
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

  function sendFrame(data: Record<string, unknown>) {
    if (socket && socket.readyState === WebSocket.OPEN) {
      socket.send(JSON.stringify(data))
    }
  }

  function subscribe(channelId: number) {
    subscribedChannels.add(channelId)
    sendFrame({ type: 'subscribe', channel_id: channelId })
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
      connected.value = true
      backoffMs = 1000
      for (const chId of subscribedChannels) {
        sendFrame({ type: 'subscribe', channel_id: chId })
      }
      if (hasConnectedOnce) reconnectListeners.forEach((fn) => fn())
      hasConnectedOnce = true
      pingTimer = window.setInterval(() => sendFrame({ type: 'ping' }), 25000)
    }

    ws.onmessage = (evt) => {
      if (socket !== ws) return
      try {
        const msg = JSON.parse(evt.data)
        if (msg?.type === 'event' && msg.event?.kind) {
          const ev: WsChannelEvent = {
            channel_id: Number(msg.channel_id),
            kind: String(msg.event.kind),
            payload: (msg.event.payload || {}) as Record<string, unknown>,
          }
          listeners.forEach((fn) => fn(ev))
        }
      } catch {
        // ignore malformed frames
      }
    }

    ws.onclose = (evt) => {
      if (socket !== ws) return
      connected.value = false
      clearTimers()
      socket = null
      if (!activeToken || evt.code === 4401 || evt.code === 4403) {
        clearReconnectNotice()
        return
      }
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
    }
    clearTimers()
    connected.value = false
    if (socket) {
      const old = socket
      socket = null
      old.close()
    }
  }

  return { connected, reconnecting, reconnectNow, connect, disconnect, subscribe, syncSubscriptions, onEvent, onReconnect }
})
