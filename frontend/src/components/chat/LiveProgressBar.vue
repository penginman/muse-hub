<script setup lang="ts">import { localizeBackendText, t as i18nText } from '@/i18n'

import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useVisibilityPoll } from '@/composables/useVisibilityPoll'
import { AlertTriangle, ChevronDown, ChevronUp, Monitor, Square } from 'lucide-vue-next'
import { channelApi } from '@/api/channels'
import type { AgentOut, LiveRunItemOut, MessageOut } from '@/types/muse'
import { stepKindLabel } from '@/utils/taskLabels'

const props = defineProps<{ channelId: number | null; thinkingMembers: AgentOut[]; messages?: MessageOut[] }>()
const emit = defineEmits<{ (e: 'openVmScreen', agentId?: number): void; (e: 'stopGenerating', agentId?: number): void }>()

const liveItems = ref<LiveRunItemOut[]>([])
const drawerOpen = ref(false)
const expandedRunId = ref<number | null>(null)
const stoppingIds = ref(new Set<number>())
const stoppingAll = ref(false)
const stopTimers = new Map<number, number>()
const barRef = ref<HTMLElement | null>(null)
const tickSec = ref(0)
let tickTimer: number | null = null
let settleTimer: number | null = null
let reqSeq = 0
let pollFailures = 0

interface DisplayRow {
  key: string
  runId: number | null
  agentId: number
  handle: string
  step: string
  draft: boolean
  elapsed: number | null
  stalled: boolean
  queuedExtra: number
  browserUrl: string | null
  browserTitle: string | null
  recentSteps: LiveRunItemOut['recent_steps']
  startedAt: string | null
}

const rows = computed<DisplayRow[]>(() => {
  const latestAgentMessageAt = new Map<number, string>()
  for (const msg of props.messages ?? []) {
    if (msg.sender_type !== 'agent' || !msg.sender_id) continue
    const previous = latestAgentMessageAt.get(msg.sender_id)
    if (!previous || Date.parse(msg.created_at) > Date.parse(previous)) latestAgentMessageAt.set(msg.sender_id, msg.created_at)
  }
  const visible = (row: DisplayRow) => {
    const repliedAt = latestAgentMessageAt.get(row.agentId)
    return !row.startedAt || !repliedAt || Date.parse(repliedAt) < Date.parse(row.startedAt)
  }
  if (liveItems.value.length > 0) {
    const byAgent = new Map<number, { primary: LiveRunItemOut; extra: number }>()
    for (const item of liveItems.value) {
      const prev = byAgent.get(item.agent_id)
      if (!prev) byAgent.set(item.agent_id, { primary: item, extra: 0 })
      else if (prev.primary.status === 'queued' && item.status !== 'queued') byAgent.set(item.agent_id, { primary: item, extra: prev.extra + 1 })
      else prev.extra += 1
    }
    return [...byAgent.values()].map(({ primary, extra }) => ({
      key: `run-${primary.run_id}`,
      runId: primary.run_id,
      agentId: primary.agent_id,
      handle: primary.handle,
      step: primary.current_step ? localizeBackendText(primary.current_step) : i18nText("chat.0182"),
      draft: (primary.current_step || '').startsWith('✍️ '),
      elapsed: primary.elapsed_seconds + tickSec.value,
      stalled: primary.stalled,
      queuedExtra: extra,
      browserUrl: primary.browser_url || null,
      browserTitle: primary.browser_title || null,
      recentSteps: primary.recent_steps || [],
      startedAt: primary.started_at,
    })).filter(visible)
  }
  return props.thinkingMembers.map((a) => ({
    key: `ag-${a.id}`,
    runId: null,
    agentId: a.id,
    handle: a.handle,
    step: a.current_step ? localizeBackendText(a.current_step) : i18nText("chat.0183"),
    draft: (a.current_step || '').startsWith('✍️ '),
    elapsed: null,
    stalled: false,
    queuedExtra: 0,
    browserUrl: null,
    browserTitle: null,
    recentSteps: [],
    startedAt: null,
  }))
})

function formatElapsed(sec: number): string {
  if (sec < 60) return `${sec}s`
  const m = Math.floor(sec / 60)
  return m < 60 ? `${m}m${String(sec % 60).padStart(2, '0')}s` : `${Math.floor(m / 60)}h${String(m % 60).padStart(2, '0')}m`
}
const hasActive = computed(() => rows.value.length > 0)
const previewRows = computed(() => rows.value.slice(0, 3))
const anyStalled = computed(() => rows.value.some((r) => r.stalled))
const overflowCount = computed(() => Math.max(0, rows.value.length - 3))

function needsVm(row: DisplayRow): boolean {
  return row.stalled || Boolean(row.browserUrl)
}

function siteLabel(row: DisplayRow): string {
  if (row.browserTitle) return row.browserTitle
  if (!row.browserUrl) return ''
  try {
    return new URL(row.browserUrl).hostname || row.browserUrl
  } catch {
    return row.browserUrl
  }
}

const showVmCta = computed(() => rows.value.some((row) => needsVm(row)))
const vmTargetAgentId = computed(() => rows.value.find((row) => needsVm(row))?.agentId)

function clearTimers() {
  if (tickTimer !== null) { window.clearInterval(tickTimer); tickTimer = null }
  if (settleTimer !== null) { window.clearTimeout(settleTimer); settleTimer = null }
}

function ensurePolling() {
  const shouldPoll = Boolean(props.channelId && (props.thinkingMembers.length > 0 || liveItems.value.length > 0))
  if (!shouldPoll) { clearTimers(); drawerOpen.value = false; return }
  if (tickTimer === null) tickTimer = window.setInterval(() => { tickSec.value += 1 }, 1000)
}

async function fetchLive() {
  const cid = props.channelId
  const seq = ++reqSeq
  if (!cid) { liveItems.value = []; ensurePolling(); return }
  try {
    const res = await channelApi.liveStatus(cid)
    if (seq !== reqSeq || cid !== props.channelId) return
    liveItems.value = res.items || []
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
  () => [props.channelId, props.thinkingMembers.map((a) => `${a.id}:${a.status}:${a.current_step}`).join(',')],
  () => {
    fetchLive()
    ensurePolling()
    if (settleTimer !== null) window.clearTimeout(settleTimer)
    if (props.channelId && props.thinkingMembers.length === 0 && liveItems.value.length > 0) {
      settleTimer = window.setTimeout(fetchLive, 450)
    }
  },
  { immediate: true },
)

useVisibilityPoll(fetchLive, 2200, () => Boolean(props.channelId && (props.thinkingMembers.length > 0 || liveItems.value.length > 0)))
onUnmounted(clearTimers)

function stepText(step: LiveRunItemOut['recent_steps'][number]): string {
  const d = step.detail || {}
  return String(d.current_step || d.text || d.status || stepKindLabel(step.kind) || '')
}

function isStopping(agentId?: number): boolean {
  return stoppingAll.value || (agentId != null && stoppingIds.value.has(agentId))
}

function clearStopping(agentId?: number): void {
  const key = agentId ?? -1
  window.clearTimeout(stopTimers.get(key))
  stopTimers.delete(key)
  if (agentId == null) stoppingAll.value = false
  else stoppingIds.value.delete(agentId)
}

function stopAll(agentId?: number): void {
  if (isStopping(agentId)) return
  if (agentId == null) stoppingAll.value = true
  else stoppingIds.value.add(agentId)
  emit('stopGenerating', agentId)
  stopTimers.set(agentId ?? -1, window.setTimeout(() => clearStopping(agentId), 3000))
}

function onDocPointerDown(event: PointerEvent): void {
  if (!drawerOpen.value) return
  const target = event.target as Node | null
  if (target && barRef.value?.contains(target)) return
  drawerOpen.value = false
}

function onDocKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape' && drawerOpen.value) drawerOpen.value = false
}

watch(() => rows.value.map((row) => row.agentId).join(','), () => {
  for (const id of [...stoppingIds.value]) {
    if (!rows.value.some((row) => row.agentId === id)) clearStopping(id)
  }
  if (stoppingAll.value && rows.value.length === 0) clearStopping()
})

onMounted(() => {
  document.addEventListener('pointerdown', onDocPointerDown)
  document.addEventListener('keydown', onDocKeydown)
})

onUnmounted(() => {
  stopTimers.forEach((timer) => window.clearTimeout(timer))
  document.removeEventListener('pointerdown', onDocPointerDown)
  document.removeEventListener('keydown', onDocKeydown)
})
</script>

<template>
  <div v-if="hasActive" ref="barRef" class="shrink-0 px-3 sm:px-6 pt-2 bg-white">
    <div
      class="w-full max-w-[780px] mx-auto rounded-2xl border overflow-hidden text-xs shadow-[0_1px_2px_rgba(0,0,0,0.03)] transition-colors"
      :class="anyStalled ? 'border-[#F5D6A8] bg-[#FFFBF4]' : 'border-[#ECECF1] bg-[#FAFAFB]'"
    >
      <!-- 展开后的滚动详情浮层（几十个 Agent 也只占固定高度） -->
      <div v-if="drawerOpen" class="border-b border-[#ECECF1] bg-white/70 px-3 py-2 max-h-48 overflow-y-auto feishu-scroll divide-y divide-[#F2F2F3]">
        <div v-for="row in rows" :key="row.key" class="py-1.5 first:pt-0 last:pb-0 space-y-1">
          <div class="flex items-center justify-between gap-2">
            <button
              type="button"
              class="flex items-center gap-1.5 min-w-0 flex-1 text-left pressable rounded-lg"
              @click="row.runId && (expandedRunId = expandedRunId === row.runId ? null : row.runId)"
            >
              <span class="w-1.5 h-1.5 rounded-full shrink-0" :class="row.stalled ? 'bg-[#FA8C16]' : 'bg-[#18181B] animate-pulse'" />
              <span class="font-medium text-[#111113] shrink-0">@{{ row.handle }}</span>
              <span v-if="row.queuedExtra > 0" class="px-1 rounded bg-[#F4F4F5] text-[#52525B] text-[10px] shrink-0">+{{ row.queuedExtra }}{{ $t('agents.0828') }}</span>
              <span v-if="row.draft" class="min-w-0 line-clamp-2 break-all text-[#52525B]" :title="row.step">{{ row.step }}</span>
              <span v-else class="min-w-0 flex-1 truncate" :class="row.stalled ? 'text-[#AD4E00] font-medium' : 'text-[#52525B]'" :title="row.step">{{ row.step }}</span>
            </button>
            <div class="flex items-center gap-1.5 shrink-0">
              <span v-if="siteLabel(row)" class="max-w-[110px] truncate px-1.5 py-0.5 rounded bg-[#FFF3E0] text-[#AD4E00] text-[10px]">{{ row.stalled ? $t('chat.0184') : '' }}{{ siteLabel(row) }}</span>
              <button v-if="needsVm(row)" type="button" class="px-1.5 py-0.5 rounded bg-[#18181B] text-white text-[10px] font-medium pressable max-sm:min-h-10" @click="emit('openVmScreen', row.agentId)">{{ $t('chat.0185') }}</button>
              <span v-if="row.elapsed !== null" class="text-[10px] font-mono text-[#8A8A93]">{{ formatElapsed(row.elapsed) }}</span>
              <button type="button" class="px-2 py-1 rounded-lg pressable text-[11px] text-[#DC2626] hover:bg-[#FEF2F2] max-sm:min-h-10 disabled:opacity-50" :disabled="isStopping(row.agentId)" @click="stopAll(row.agentId)">{{ isStopping(row.agentId) ? $t('chat.0186') : $t('chat.0187') }}</button>
            </div>
          </div>
          <div v-if="row.runId && expandedRunId === row.runId && row.recentSteps.length" class="pl-3 space-y-0.5 text-[11px] text-[#8A8A93] max-h-24 overflow-y-auto feishu-scroll">
            <div v-for="s in row.recentSteps" :key="s.id" class="flex items-center justify-between gap-2">
              <span class="truncate">{{ s.step_no }}. {{ stepText(s) }}</span>
              <span class="text-[10px] shrink-0">{{ stepKindLabel(s.kind) }}</span>
            </div>
          </div>
        </div>
      </div>

      <!-- 单行紧凑状态条，与输入框同宽对齐 -->
      <div class="h-10 pl-2 pr-1.5 sm:pl-3 sm:pr-2 flex items-center justify-between gap-2">
        <button type="button" class="flex items-center gap-2 min-w-0 flex-1 h-full text-left pressable" :aria-expanded="drawerOpen" :aria-label="$t('common.2563')" @click="drawerOpen = !drawerOpen">
          <span v-if="anyStalled" class="w-4 h-4 flex items-center justify-center shrink-0">
            <AlertTriangle class="w-3.5 h-3.5 text-[#D46B08]" />
          </span>
          <span v-else class="relative w-4 h-4 flex items-center justify-center shrink-0">
            <span class="absolute w-3.5 h-3.5 rounded-full bg-[#E4E4E8]" />
            <span class="w-1.5 h-1.5 rounded-full bg-[#18181B]" />
          </span>

          <template v-if="rows.length === 1">
            <span class="font-medium text-[#111113] shrink-0">@{{ rows[0].handle }}</span>
            <span class="truncate text-[13px]" :class="rows[0].draft ? 'text-[#111113]' : rows[0].stalled ? 'text-[#AD4E00] font-medium' : 'text-[#52525B]'">{{ rows[0].step }}</span>
            <span v-if="siteLabel(rows[0])" class="hidden sm:inline max-w-[180px] truncate px-1.5 py-0.5 rounded bg-[#FFF3E0] text-[#AD4E00] text-[10px]">{{ rows[0].stalled ? $t('chat.0184') : '' }}{{ siteLabel(rows[0]) }}</span>
            <span v-if="rows[0].elapsed !== null" class="text-[11px] font-mono tabular-nums shrink-0" :class="rows[0].stalled ? 'text-[#AD4E00]' : 'text-[#8A8A93]'">{{ formatElapsed(rows[0].elapsed) }}</span>
          </template>

          <template v-else>
            <span class="px-1.5 py-0.5 rounded-full text-[11px] font-medium shrink-0" :class="anyStalled ? 'bg-[#FFE7BA] text-[#AD4E00]' : 'bg-[#ECECEF] text-[#111113]'">
              {{ rows.length }}{{ $t('chat.0188') }}</span>
            <span class="truncate text-[#52525B]">
              <template v-for="(r, idx) in previewRows" :key="r.key">
                <span v-if="idx > 0" class="mx-1 text-[#D4D4D8]">·</span>
                <span class="font-medium text-[#111113]">@{{ r.handle }}</span>
                <span v-if="r.elapsed !== null" class="ml-0.5 font-mono text-[11px] text-[#8A8A93]">{{ formatElapsed(r.elapsed) }}</span>
              </template>
              <span v-if="overflowCount > 0" class="ml-1 text-[#111113] font-medium">+{{ overflowCount }}</span>
            </span>
          </template>

          <ChevronUp v-if="drawerOpen" class="w-3.5 h-3.5 text-[#A1A1AA] shrink-0" />
          <ChevronDown v-else class="w-3.5 h-3.5 text-[#A1A1AA] shrink-0" />
        </button>

        <div class="flex items-center gap-1.5 shrink-0">
          <button v-if="showVmCta" type="button" class="h-8 sm:h-7 px-2.5 rounded-full pressable bg-[#18181B] hover:bg-[#27272A] text-white text-[11px] font-medium inline-flex items-center gap-1" @click="emit('openVmScreen', vmTargetAgentId)">
            <Monitor class="w-3 h-3" />{{ $t('chat.0185') }}</button>
          <button type="button" class="h-8 sm:h-7 px-2.5 rounded-full border border-[#E4E4E8] bg-white pressable hover:border-[#FECACA] hover:bg-[#FEF2F2] hover:text-[#DC2626] text-[#52525B] text-[11px] font-medium inline-flex items-center gap-1 disabled:opacity-50" :disabled="stoppingAll" @click="stopAll()">
            <Square class="w-2.5 h-2.5 fill-current" />{{ stoppingAll ? $t('chat.0186') : rows.length > 1 ? $t('chat.0189') : $t('chat.0187') }}
          </button>
        </div>
      </div>
    </div>
  </div>
</template>
