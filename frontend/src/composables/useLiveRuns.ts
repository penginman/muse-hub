import { computed, onUnmounted, ref, watch, type ComputedRef } from 'vue'
import { channelApi } from '@/api/channels'
import { localizeBackendText, t as i18nText } from '@/i18n'
import type { AgentOut, LiveRunItemOut, MessageOut } from '@/types/muse'
import { useVisibilityPoll } from '@/composables/useVisibilityPoll'

export interface LiveRunRow {
  key: string
  runId: number | null
  agentId: number
  handle: string
  displayName: string
  status: string
  queuePosition: number | null
  step: string
  draft: boolean
  elapsed: number | null
  stalled: boolean
  browserUrl: string | null
  browserTitle: string | null
  recentSteps: LiveRunItemOut['recent_steps']
  startedAt: string | null
}

// LiveProgressBar and ExecutionStatusPane poll the same channel; share one
// in-flight request and a short-lived result instead of doubling traffic.
const sharedFetches = new Map<number, { at: number; promise: Promise<LiveRunItemOut[]> }>()

function fetchLiveItems(channelId: number): Promise<LiveRunItemOut[]> {
  const existing = sharedFetches.get(channelId)
  if (existing && Date.now() - existing.at < 1500) return existing.promise
  const promise = channelApi.liveStatus(channelId)
    .then((res) => res.items || [])
    .catch((error) => {
      sharedFetches.delete(channelId)
      throw error
    })
  sharedFetches.set(channelId, { at: Date.now(), promise })
  return promise
}

export function clearLiveRunsFetchCache(): void {
  sharedFetches.clear()
}

const ACTIVE_AGENT_STATUSES = ['working', 'thinking', 'discussing', 'waiting_human']
const STATUS_RANK: Record<string, number> = { waiting_approval: 0, running: 1, queued: 2 }

export function useLiveRuns(options: {
  channelId: () => number | null
  members: () => AgentOut[]
  messages?: () => MessageOut[]
}): { rows: ComputedRef<LiveRunRow[]>; refresh: () => Promise<void> } {
  const liveItems = ref<LiveRunItemOut[]>([])
  const tickSec = ref(0)
  let tickTimer: number | null = null
  let settleTimer: number | null = null
  let reqSeq = 0
  let pollFailures = 0

  const activeMembers = computed(() =>
    options.members().filter((agent) => ACTIVE_AGENT_STATUSES.includes(agent.status)),
  )
  const shouldPoll = computed(() =>
    Boolean(options.channelId() && (activeMembers.value.length > 0 || liveItems.value.length > 0)),
  )

  const rows = computed<LiveRunRow[]>(() => {
    const membersById = new Map(options.members().map((agent) => [agent.id, agent]))
    const latestAgentMessageAt = new Map<number, string>()
    for (const msg of options.messages?.() ?? []) {
      if (msg.sender_type !== 'agent' || !msg.sender_id) continue
      const previous = latestAgentMessageAt.get(msg.sender_id)
      if (!previous || Date.parse(msg.created_at) > Date.parse(previous)) {
        latestAgentMessageAt.set(msg.sender_id, msg.created_at)
      }
    }
    const visible = (row: LiveRunRow) => {
      const repliedAt = latestAgentMessageAt.get(row.agentId)
      return !row.startedAt || !repliedAt || Date.parse(repliedAt) < Date.parse(row.startedAt)
    }
    if (liveItems.value.length > 0) {
      return liveItems.value
        .map((item) => ({
          key: `run-${item.run_id}`,
          runId: item.run_id,
          agentId: item.agent_id,
          handle: item.handle,
          displayName: membersById.get(item.agent_id)?.display_name || item.handle,
          status: item.status,
          queuePosition: item.queue_position ?? null,
          step: item.current_step ? localizeBackendText(item.current_step) : i18nText('chat.0182'),
          draft: (item.current_step || '').startsWith('✍️ '),
          elapsed: item.elapsed_seconds + tickSec.value,
          stalled: item.stalled,
          browserUrl: item.browser_url || null,
          browserTitle: item.browser_title || null,
          recentSteps: item.recent_steps || [],
          startedAt: item.started_at,
        }))
        .filter(visible)
        .sort((a, b) =>
          (STATUS_RANK[a.status] ?? 3) - (STATUS_RANK[b.status] ?? 3)
          || (a.queuePosition ?? 0) - (b.queuePosition ?? 0)
          || a.agentId - b.agentId,
        )
    }
    return activeMembers.value.map((agent) => ({
      key: `ag-${agent.id}`,
      runId: null,
      agentId: agent.id,
      handle: agent.handle,
      displayName: agent.display_name || agent.handle,
      status: agent.status === 'waiting_human' ? 'waiting_approval' : 'running',
      queuePosition: null,
      step: agent.current_step ? localizeBackendText(agent.current_step) : i18nText('chat.0183'),
      draft: (agent.current_step || '').startsWith('✍️ '),
      elapsed: null,
      stalled: false,
      browserUrl: null,
      browserTitle: null,
      recentSteps: [],
      startedAt: null,
    }))
  })

  function clearTimers() {
    if (tickTimer !== null) { window.clearInterval(tickTimer); tickTimer = null }
    if (settleTimer !== null) { window.clearTimeout(settleTimer); settleTimer = null }
  }

  function ensurePolling() {
    if (!shouldPoll.value) { clearTimers(); return }
    if (tickTimer === null) tickTimer = window.setInterval(() => { tickSec.value += 1 }, 1000)
  }

  async function refresh(): Promise<void> {
    const channelId = options.channelId()
    const seq = ++reqSeq
    if (!channelId) { liveItems.value = []; ensurePolling(); return }
    try {
      const items = await fetchLiveItems(channelId)
      if (seq !== reqSeq || channelId !== options.channelId()) return
      liveItems.value = items
      pollFailures = 0
      tickSec.value = 0
      ensurePolling()
    } catch {
      tickSec.value = 0
      pollFailures += 1
      if (pollFailures >= 2) liveItems.value = []
    }
  }

  watch(
    () => [
      options.channelId(),
      activeMembers.value.map((agent) => `${agent.id}:${agent.status}:${agent.current_step}`).join(','),
    ],
    () => {
      void refresh()
      ensurePolling()
      if (settleTimer !== null) window.clearTimeout(settleTimer)
      if (options.channelId() && activeMembers.value.length === 0 && liveItems.value.length > 0) {
        settleTimer = window.setTimeout(() => { void refresh() }, 450)
      }
    },
    { immediate: true },
  )

  useVisibilityPoll(refresh, 2200, () => shouldPoll.value)
  onUnmounted(clearTimers)

  return { rows, refresh }
}

export function formatLiveElapsed(sec: number): string {
  if (sec < 60) return `${sec}s`
  const minutes = Math.floor(sec / 60)
  return minutes < 60
    ? `${minutes}m${String(sec % 60).padStart(2, '0')}s`
    : `${Math.floor(minutes / 60)}h${String(minutes % 60).padStart(2, '0')}m`
}
