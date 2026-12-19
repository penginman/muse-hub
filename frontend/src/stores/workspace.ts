import { t as i18nText } from '@/i18n'
import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import { agentApi } from '@/api/agents'
import { channelApi } from '@/api/channels'
import { interactionApi } from '@/api/interactions'
import { taskApi } from '@/api/tasks'
import { useWsStore, type WsChannelEvent } from '@/stores/ws'
import { useOutboxStore, type OutboxEntry } from '@/stores/outbox'
import { ApiError } from '@/api/client'
import { useAuthStore } from '@/stores/auth'
import type {
  AgentOut,
  ChannelOut,
  ContextBundleOut,
  InteractionOut,
  MessageOut,
  MuseNativeTaskOut,
  TaskOut,
} from '@/types/muse'

export interface ToastItem {
  id: number
  text: string
  tone: 'info' | 'success' | 'error'
}

export const useWorkspaceStore = defineStore('workspace', () => {
  const channels = ref<ChannelOut[]>([])
  const agents = ref<AgentOut[]>([])
  const activeChannelId = ref<number | null>(null)
  const messages = ref<MessageOut[]>([])
  const hasMoreMessages = ref(false)
  const loadingOlderMessages = ref(false)
  const loadingMessages = ref(false)
  const initialLoading = ref(true)
  const tasks = ref<TaskOut[]>([])
  const museNativeTasks = ref<MuseNativeTaskOut[]>([])
  const museNativeLoading = ref(false)
  const interactions = ref<InteractionOut[]>([])
  const contextBundle = ref<ContextBundleOut | null>(null)
  const unreadByChannel = ref<Record<number, number>>({})
  const lastPreviewByChannel = ref<Record<number, string>>({})
  const toasts = ref<ToastItem[]>([])
  const latestHandshakedAgentId = ref<number | null>(null)
  // Bumped on ticket.updated for the active channel; the task tab watches it.
  const ticketRefreshSeq = ref(0)
  let toastSeq = 0
  const toastTimers = new Map<number, number>()
  let lastToast: { text: string; tone: ToastItem['tone']; at: number; id: number } | null = null
  let unsubWs: (() => void) | null = null
  let unsubReconnect: (() => void) | null = null
  let unsubResync: (() => void) | null = null
  let channelLoadSeq = 0
  let outboxRetryTimer: number | null = null
  const messagesByChannel = new Map<number, { items: MessageOut[]; hasMore: boolean }>()

  function notifyDesktop(title: string, body: string) {
    if (typeof window === 'undefined' || !('Notification' in window)) return
    if (document.visibilityState === 'visible') return
    if (Notification.permission === 'granted') {
      new Notification(title, { body: body.slice(0, 140) })
    }
  }

  const activeChannel = computed(() => channels.value.find((c) => c.id === activeChannelId.value) || null)
  const pendingInteractions = computed(() => interactions.value.filter((i) => i.status === 'pending'))
  const totalUnread = computed(() => Object.values(unreadByChannel.value).reduce((a, b) => a + b, 0))
  const onlineAgentCount = computed(
    () => agents.value.filter((a) => !['offline', 'pending_handshake', 'auth_expired'].includes(a.status)).length,
  )

  function pushToast(text: string, tone: ToastItem['tone'] = 'info') {
    const now = Date.now()
    if (lastToast && lastToast.text === text && lastToast.tone === tone && now - lastToast.at < 1500 && toasts.value.some((t) => t.id === lastToast!.id)) {
      lastToast.at = now
      window.clearTimeout(toastTimers.get(lastToast.id))
      toastTimers.set(lastToast.id, window.setTimeout(() => dismissToast(lastToast!.id), 3200))
      return
    }
    const id = ++toastSeq
    if (toasts.value.length >= 3) dismissToast(toasts.value[0].id)
    toasts.value.push({ id, text, tone })
    lastToast = { text, tone, at: now, id }
    toastTimers.set(id, window.setTimeout(() => dismissToast(id), 3200))
  }

  function dismissToast(id: number) {
    window.clearTimeout(toastTimers.get(id))
    toasts.value = toasts.value.filter((t) => t.id !== id)
    toastTimers.delete(id)
    if (lastToast?.id === id) lastToast = null
  }

  async function refreshAll() {
    const [chRes, agRes, interRes] = await Promise.allSettled([
      channelApi.list(1, 100),
      agentApi.list(1, 100),
      interactionApi.list(undefined, undefined, 1, 100),
    ])
    if (chRes.status === 'fulfilled') channels.value = chRes.value.items
    if (agRes.status === 'fulfilled') agents.value = agRes.value.items
    if (interRes.status === 'fulfilled') interactions.value = interRes.value.items
    useWsStore().syncSubscriptions(channels.value.map((c) => c.id))
    if (!activeChannelId.value && channels.value.length > 0) {
      const general = channels.value.find((c) => c.slug === 'general') || channels.value[0]
      await selectChannel(general.id)
    } else if (activeChannelId.value) {
      await loadActiveChannelData(activeChannelId.value)
    }
    initialLoading.value = false
  }

  async function loadMuseNativeTasks(channelId?: number) {
    const cid = channelId ?? activeChannelId.value ?? undefined
    museNativeLoading.value = true
    try {
      const res = await taskApi.listMuseNative(cid)
      if (!cid || cid === activeChannelId.value) museNativeTasks.value = res.items
    } catch {
      // ignore transient Meta sync errors
    } finally {
      museNativeLoading.value = false
    }
  }

  async function loadActiveChannelData(channelId: number) {
    const seq = ++channelLoadSeq
    const isCurrent = () => seq === channelLoadSeq && channelId === activeChannelId.value
    const msgPromise = channelApi.listMessages(channelId, 1, 60).then((res) => {
      messagesByChannel.set(channelId, { items: res.items, hasMore: Boolean(res.has_more) })
      const last = res.items[res.items.length - 1]
      if (last) lastPreviewByChannel.value[channelId] = `${last.sender_name}: ${last.content}`
      if (!isCurrent()) return
      messages.value = res.items
      hasMoreMessages.value = Boolean(res.has_more)
      loadingMessages.value = false
    }).catch(() => {
      if (isCurrent()) loadingMessages.value = false
    })
    const taskPromise = taskApi.list(channelId, 1, 50).then((res) => {
      if (isCurrent()) tasks.value = res.items
    }).catch(() => {
      if (isCurrent()) tasks.value = []
    })
    const ctxPromise = channelApi.getContext(channelId).then((res) => {
      if (isCurrent()) contextBundle.value = res
    }).catch(() => {
      if (isCurrent()) contextBundle.value = null
    })
    const interPromise = interactionApi.list(undefined, undefined, 1, 100).then((res) => {
      if (isCurrent()) interactions.value = res.items
    }).catch(() => {})
    loadMuseNativeTasks(channelId)
    await Promise.allSettled([msgPromise, taskPromise, ctxPromise, interPromise])
  }

  async function loadOlderMessages(): Promise<number> {
    if (!activeChannelId.value || !hasMoreMessages.value || loadingOlderMessages.value) return 0
    const cid = activeChannelId.value
    const oldestId = messages.value[0]?.id
    if (!oldestId) return 0
    loadingOlderMessages.value = true
    try {
      const res = await channelApi.listMessages(cid, 1, 50, undefined, oldestId)
      if (cid !== activeChannelId.value) return 0
      const existing = new Set(messages.value.map((m) => m.id))
      const older = res.items.filter((m) => !existing.has(m.id))
      if (older.length) messages.value = [...older, ...messages.value]
      hasMoreMessages.value = Boolean(res.has_more)
      messagesByChannel.set(cid, { items: messages.value, hasMore: hasMoreMessages.value })
      return older.length
    } finally {
      loadingOlderMessages.value = false
    }
  }

  async function selectChannel(channelId: number) {
    const changed = activeChannelId.value !== channelId
    activeChannelId.value = channelId
    unreadByChannel.value[channelId] = 0
    if (changed) {
      const cached = messagesByChannel.get(channelId)
      messages.value = cached ? [...cached.items] : []
      hasMoreMessages.value = cached ? cached.hasMore : false
      loadingMessages.value = !cached
      tasks.value = []
      contextBundle.value = null
      museNativeTasks.value = []
    }
    useWsStore().subscribe(channelId)
    await loadActiveChannelData(channelId)
  }

  function upsertMessage(channelId: number, msg: MessageOut) {
    const cached = messagesByChannel.get(channelId)
    if (!cached && channelId !== activeChannelId.value) return
    const items = cached ? [...cached.items] : [...messages.value]
    const idx = items.findIndex((m) => m.id === msg.id)
    if (idx === -1) items.push(msg)
    else items[idx] = msg
    messagesByChannel.set(channelId, {
      items,
      hasMore: cached ? cached.hasMore : hasMoreMessages.value,
    })
    if (channelId === activeChannelId.value) messages.value = [...items]
    else trimInactiveCache(channelId)
  }

  function removeMessage(channelId: number, messageId: number) {
    const cached = messagesByChannel.get(channelId)
    if (cached) messagesByChannel.set(channelId, { ...cached, items: cached.items.filter((m) => m.id !== messageId) })
    if (channelId === activeChannelId.value) messages.value = messages.value.filter((m) => m.id !== messageId)
  }

  function clearChannelMessages(channelId: number) {
    const cached = messagesByChannel.get(channelId)
    if (cached) messagesByChannel.set(channelId, { items: [], hasMore: false })
    if (channelId === activeChannelId.value) {
      messages.value = []
      hasMoreMessages.value = false
    }
    delete lastPreviewByChannel.value[channelId]
  }

  function dropChannelCache(channelId: number) {
    messagesByChannel.delete(channelId)
  }

  async function openDmWithAgent(agentId: number) {
    const existing = channels.value.find((c) => c.channel_type === 'dm' && c.dm_agent_id === agentId)
    if (existing) { await selectChannel(existing.id); return }
    const ch = await channelApi.getOrCreateDm(agentId)
    const idx = channels.value.findIndex((c) => c.id === ch.id)
    if (idx === -1) channels.value.unshift(ch)
    else channels.value[idx] = ch
    await selectChannel(ch.id)
  }

  function handleWsEvent(ev: WsChannelEvent) {
    const { channel_id: chId, kind, payload } = ev
    if (kind === 'message.created') {
      const msg = payload as unknown as MessageOut
      lastPreviewByChannel.value[chId] = `${msg.sender_name}: ${msg.content}`
      if (chId === activeChannelId.value) {
        if (!messages.value.some((m) => m.id === msg.id)) {
          messages.value.push(msg)
          messagesByChannel.set(chId, { items: [...messages.value], hasMore: hasMoreMessages.value })
        }
      } else {
        const cached = messagesByChannel.get(chId)
        if (cached && !cached.items.some((m) => m.id === msg.id)) {
          cached.items = [...cached.items, msg]
          trimInactiveCache(chId)
        }
        unreadByChannel.value[chId] = (unreadByChannel.value[chId] || 0) + 1
      }
      if (msg.msg_type === 'approval') {
        interactionApi.list(undefined, undefined, 1, 100).then((r) => (interactions.value = r.items)).catch(() => {})
        notifyDesktop(i18nText("common.10444", { "0": msg.sender_name }), msg.content)
      } else if (msg.sender_type === 'agent' && msg.meta?.proactive_push) {
        notifyDesktop(i18nText("common.10445", { "0": msg.sender_name }), msg.content)
      }
      return
    }
    if (kind === 'message.updated') {
      const msg = payload as unknown as MessageOut
      upsertMessage(chId, msg)
      return
    }
    if (kind === 'message.deleted') {
      const delId = Number(payload.id || payload.message_id)
      removeMessage(chId, delId)
      return
    }
    if (kind === 'channel.cleared') {
      clearChannelMessages(chId)
      return
    }
    if (kind === 'agent.handshaked') {
      const id = Number(payload.id || payload.agent_id)
      latestHandshakedAgentId.value = id
      pushToast(i18nText("common.10446", { "0": String(payload.handle || '') }), 'success')
      agentApi.list(1, 100).then((r) => (agents.value = r.items)).catch(() => {})
      channelApi.list(1, 100).then((r) => (channels.value = r.items)).catch(() => {})
      return
    }
    if (kind === 'agent.status') {
      const id = Number(payload.agent_id || payload.id)
      const target = agents.value.find((a) => a.id === id)
      if (target) {
        if (payload.status) target.status = String(payload.status) as AgentOut['status']
        if ('current_step' in payload) target.current_step = (payload.current_step as string | null) ?? null
        if (typeof payload.progress === 'number') target.progress = payload.progress
        if ('current_task_id' in payload) target.current_task_id = (payload.current_task_id as number | null) ?? null
      }
      return
    }
    if (kind === 'agent.updated' || kind === 'agent.avatar.updated') {
      const id = Number(payload.agent_id || payload.id)
      if ('custom_avatar_url' in payload || 'hub_avatar_url' in payload) {
        const url = ((payload.custom_avatar_url ?? payload.hub_avatar_url) as string | null) ?? null
        const target = agents.value.find((a) => a.id === id)
        if (target) target.custom_avatar_url = url
        // ChannelMembersPane reads the members copy, not the agents list.
        for (const channel of channels.value) {
          for (const member of channel.members ?? []) {
            if (member.agent_id === id) member.custom_avatar_url = url
          }
        }
      } else {
        agentApi.list(1, 100).then((r) => (agents.value = r.items)).catch(() => {})
      }
      return
    }
    if (kind === 'task.updated' && chId === activeChannelId.value) {
      taskApi.list(chId, 1, 50).then((r) => (tasks.value = r.items)).catch(() => {})
      return
    }
    if ((kind === 'ticket.updated' || kind === 'ticket.created') && chId === activeChannelId.value) {
      ticketRefreshSeq.value += 1
      return
    }
    if (kind === 'muse.tasks.updated' && chId === activeChannelId.value) {
      loadMuseNativeTasks(chId)
      return
    }
    if (kind === 'context.updated' && chId === activeChannelId.value) {
      channelApi.getContext(chId).then((ctx) => {
        if (chId === activeChannelId.value) contextBundle.value = ctx
      }).catch(() => {})
      return
    }
    if (kind === 'channel.muted') {
      const ch = channels.value.find((c) => c.id === chId)
      if (ch) ch.is_muted = Boolean(payload.is_muted)
      return
    }
    if (kind === 'member.updated' || kind === 'channel.updated') {
      channelApi.list(1, 100).then((r) => {
        channels.value = r.items
      }).catch(() => {})
      return
    }
    if (kind === 'interaction.resolved') {
      interactionApi.list(undefined, undefined, 1, 100).then((r) => (interactions.value = r.items)).catch(() => {})
      agentApi.list(1, 100).then((r) => (agents.value = r.items)).catch(() => {})
    }
  }

  async function syncMissedOnReconnect() {
    if (!activeChannelId.value) return
    const channelId = activeChannelId.value
    const lastId = messages.value[messages.value.length - 1]?.id
    try {
      const res = await channelApi.listMessages(channelId, 1, 100, lastId)
      for (const m of res.items) {
        if (!messages.value.some((existing) => existing.id === m.id)) messages.value.push(m)
      }
      const inter = await interactionApi.list(undefined, undefined, 1, 100)
      interactions.value = inter.items
    } catch {
      // ignore reconnect sync error
    } finally {
      useWsStore().markResynced(channelId)
    }
  }

  function reconcileChannel(channelId: number) {
    if (channelId === activeChannelId.value) {
      void syncMissedOnReconnect()
    } else {
      // Not on screen: drop the stale cache so the next open refetches
      // instead of showing a stream with a known gap.
      dropChannelCache(channelId)
      useWsStore().markResynced(channelId)
    }
  }

  // Inactive channels keep only a tail in memory; reopening refetches the
  // rest (hasMore stays true so older history remains reachable).
  const INACTIVE_CACHE_LIMIT = 200
  function trimInactiveCache(channelId: number) {
    if (channelId === activeChannelId.value) return
    const cached = messagesByChannel.get(channelId)
    if (cached && cached.items.length > INACTIVE_CACHE_LIMIT) {
      messagesByChannel.set(channelId, {
        items: cached.items.slice(-INACTIVE_CACHE_LIMIT),
        hasMore: true,
      })
    }
  }

  function lastKnownMessageId(channelId: number): number {
    const items = channelId === activeChannelId.value
      ? messages.value
      : messagesByChannel.get(channelId)?.items ?? []
    return items.reduce((max, m) => Math.max(max, m.id), 0)
  }

  /**
   * Reconciliation for an outbox entry whose earlier send may already
   * have landed (response lost / page closed mid-send): an equivalent
   * human message after the queued baseline means it is already sent.
   */
  async function outboxAlreadyLanded(entry: OutboxEntry): Promise<boolean> {
    const res = entry.baselineMessageId > 0
      ? await channelApi.listMessages(entry.channelId, 1, 100, entry.baselineMessageId)
      : await channelApi.listMessages(entry.channelId, 1, 60)
    const landed = res.items.find((m) => {
      if (m.sender_type !== 'human' || m.content.trim() !== entry.content.trim()) return false
      if (entry.baselineMessageId > 0 && m.id <= entry.baselineMessageId) return false
      if (entry.baselineMessageId === 0
        && new Date(m.created_at).getTime() < entry.createdAt - 10_000) return false
      if (entry.attachmentIds.length) {
        const landedIds = new Set((m.meta?.attachments ?? []).map((a) => a.file_id))
        if (!entry.attachmentIds.every((id) => landedIds.has(id))) return false
      }
      return true
    })
    if (landed) upsertMessage(entry.channelId, landed)
    return Boolean(landed)
  }

  async function flushOutbox() {
    const outbox = useOutboxStore()
    if (outbox.pendingCount === 0) return
    if (typeof navigator !== 'undefined' && navigator.onLine === false) return
    const result = await outbox.flush(
      async (entry) => {
        const sent = await channelApi.postMessage(
          entry.channelId, entry.content, entry.mode, entry.attachmentIds,
        )
        upsertMessage(entry.channelId, sent)
      },
      outboxAlreadyLanded,
      // Never auto-send another account's queued messages on a shared
      // browser; ownerless entries (queued before owner scoping) flush.
      (entry) => !entry.owner || entry.owner === useAuthStore().user?.username,
    )
    if (result.remaining > 0 && outboxRetryTimer === null && typeof window !== 'undefined') {
      // No reconnect event may follow a plain 5xx while the socket stays
      // open, so retry on a timer as well as on reconnect.
      outboxRetryTimer = window.setTimeout(() => {
        outboxRetryTimer = null
        void flushOutbox()
      }, 15_000)
    }
    for (const { error } of result.dropped) {
      pushToast(
        i18nText('chat.0264', { '0': error instanceof ApiError ? error.message : '' }),
        'error',
      )
    }
  }

  function bindRealtime(token: string) {
    const ws = useWsStore()
    if (unsubWs) unsubWs()
    if (unsubReconnect) unsubReconnect()
    if (unsubResync) unsubResync()
    unsubWs = ws.onEvent(handleWsEvent)
    unsubReconnect = ws.onReconnect(async () => {
      await syncMissedOnReconnect()
      await flushOutbox()
    })
    unsubResync = ws.onResyncRequired(reconcileChannel)
    ws.connect(token)
    // Entries queued in a previous session (or while offline) flush as
    // soon as we are back; a transient failure simply keeps them queued.
    void flushOutbox()
    if (typeof window !== 'undefined' && 'Notification' in window && Notification.permission === 'default') {
      Notification.requestPermission().catch(() => {})
    }
  }

  function teardownRealtime() {
    if (unsubWs) {
      unsubWs()
      unsubWs = null
    }
    if (unsubReconnect) {
      unsubReconnect()
      unsubReconnect = null
    }
    if (unsubResync) {
      unsubResync()
      unsubResync = null
    }
    messagesByChannel.clear()
    if (outboxRetryTimer !== null) {
      window.clearTimeout(outboxRetryTimer)
      outboxRetryTimer = null
    }
    loadingMessages.value = false
    useWsStore().disconnect(true)
  }

  return {
    channels, agents, activeChannelId, activeChannel, messages, hasMoreMessages, loadingOlderMessages, loadingMessages, initialLoading,
    tasks, museNativeTasks, museNativeLoading, interactions, contextBundle, unreadByChannel, lastPreviewByChannel,
    toasts, latestHandshakedAgentId, ticketRefreshSeq, pendingInteractions, totalUnread, onlineAgentCount, pushToast, refreshAll,
    loadActiveChannelData, loadOlderMessages, loadMuseNativeTasks, selectChannel, openDmWithAgent, bindRealtime, handleWsEvent,
    teardownRealtime, upsertMessage, removeMessage, clearChannelMessages, dropChannelCache,
    lastKnownMessageId, flushOutbox,
  }
})
