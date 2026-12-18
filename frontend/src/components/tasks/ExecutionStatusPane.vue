<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import { Activity, AlertTriangle, ChevronDown, Monitor, Square } from 'lucide-vue-next'
import { t as i18nText } from '@/i18n'
import { formatLiveElapsed, useLiveRuns, type LiveRunRow } from '@/composables/useLiveRuns'
import { stepKindLabel } from '@/utils/taskLabels'
import type { AgentOut, MessageOut } from '@/types/muse'

const props = defineProps<{ channelId: number | null; agents: AgentOut[]; messages?: MessageOut[] }>()
const emit = defineEmits<{
  (e: 'openVmScreen', agentId?: number): void
  (e: 'stopGenerating', agentId?: number): void
}>()

const { rows } = useLiveRuns({
  channelId: () => props.channelId,
  members: () => props.agents,
  messages: () => props.messages ?? [],
})

const expandedRunId = ref<number | null>(null)
const stoppingIds = ref(new Set<number>())
const stoppingAll = ref(false)
const stopTimers = new Map<number, number>()

const runningCount = computed(() => rows.value.filter((row) => row.status === 'running').length)
const queuedCount = computed(() => rows.value.filter((row) => row.status === 'queued').length)
const waitingCount = computed(() => rows.value.filter((row) => row.status === 'waiting_approval').length)

function statusLabel(row: LiveRunRow): string {
  if (row.stalled) return i18nText('layout.0107')
  if (row.status === 'waiting_approval') return i18nText('layout.0101')
  if (row.status === 'queued') {
    return row.queuePosition
      ? i18nText('layout.0111', { 0: row.queuePosition })
      : i18nText('layout.0100')
  }
  return i18nText('layout.0099')
}

function statusClass(row: LiveRunRow): string {
  if (row.stalled) return 'bg-[#FFF3E0] text-[#AD4E00] dark:bg-[#B45309]/20 dark:text-[#FBBF24]'
  if (row.status === 'waiting_approval') return 'bg-[#FEF3C7] text-[#92400E] dark:bg-[#92400E]/25 dark:text-[#FCD34D]'
  if (row.status === 'queued') return 'bg-[#F4F4F5] text-[#52525B]'
  return 'bg-[#18181B] text-white'
}

function siteLabel(row: LiveRunRow): string {
  if (row.browserTitle) return row.browserTitle
  if (!row.browserUrl) return ''
  try {
    return new URL(row.browserUrl).hostname || row.browserUrl
  } catch {
    return row.browserUrl
  }
}

function stepText(step: LiveRunRow['recentSteps'][number]): string {
  const detail = step.detail || {}
  return String(detail.current_step || detail.text || detail.status || stepKindLabel(step.kind) || '')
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

function stop(agentId?: number): void {
  if (isStopping(agentId)) return
  if (agentId == null) stoppingAll.value = true
  else stoppingIds.value.add(agentId)
  emit('stopGenerating', agentId)
  stopTimers.set(agentId ?? -1, window.setTimeout(() => clearStopping(agentId), 3000))
}

watch(() => rows.value.map((row) => row.agentId).join(','), () => {
  for (const id of [...stoppingIds.value]) {
    if (!rows.value.some((row) => row.agentId === id)) clearStopping(id)
  }
  if (stoppingAll.value && rows.value.length === 0) clearStopping()
})

onUnmounted(() => stopTimers.forEach((timer) => window.clearTimeout(timer)))
</script>

<template>
  <section class="space-y-2">
    <div class="flex items-center justify-between gap-2 px-0.5">
      <span class="inline-flex items-center gap-1.5 font-semibold text-[#111113]">
        <Activity class="h-3.5 w-3.5" />{{ $t('layout.0096') }}
      </span>
      <button
        v-if="rows.length > 1"
        type="button"
        class="min-h-10 sm:min-h-0 inline-flex items-center gap-1 rounded-full border border-[#E4E4E8] bg-white px-2 py-1 text-[11px] font-medium text-[#52525B] hover:border-[#FECACA] hover:bg-[#FEF2F2] hover:text-[#DC2626] disabled:opacity-50"
        :disabled="stoppingAll"
        @click="stop()"
      >
        <Square class="h-2.5 w-2.5 fill-current" />{{ stoppingAll ? $t('chat.0186') : $t('chat.0189') }}
      </button>
    </div>

    <div v-if="rows.length" class="flex flex-wrap items-center gap-1.5 px-0.5 text-[11px] text-[#52525B]">
      <span class="rounded-full bg-[#F4F4F5] px-2 py-0.5">{{ $t('layout.0099') }} {{ runningCount }}</span>
      <span class="rounded-full bg-[#F4F4F5] px-2 py-0.5">{{ $t('layout.0100') }} {{ queuedCount }}</span>
      <span
        class="rounded-full px-2 py-0.5"
        :class="waitingCount ? 'bg-[#FEF3C7] text-[#92400E] dark:bg-[#92400E]/25 dark:text-[#FCD34D]' : 'bg-[#F4F4F5]'"
      >{{ $t('layout.0101') }} {{ waitingCount }}</span>
    </div>

    <div v-if="!rows.length" class="rounded-xl border border-[#EAEAEF] bg-white px-3 py-6 text-center">
      <p class="font-medium text-[#111113]">{{ $t('layout.0097') }}</p>
      <p class="mt-0.5 text-[11px] text-[#8A8A93]">{{ $t('layout.0098') }}</p>
    </div>

    <div
      v-for="row in rows"
      :key="row.key"
      class="space-y-1.5 rounded-xl border bg-white p-3"
      :class="row.stalled ? 'border-[#F5D6A8] dark:border-[#B45309]/40' : 'border-[#EAEAEF]'"
    >
      <div class="flex items-start justify-between gap-2">
        <div class="min-w-0">
          <span class="font-medium text-[#111113]">{{ row.displayName }}</span>
          <span class="ml-1 text-[11px] text-[#8A8A93]">@{{ row.handle }}</span>
        </div>
        <span class="inline-flex shrink-0 items-center gap-1 rounded-full px-2 py-0.5 text-[10px] font-medium" :class="statusClass(row)">
          <AlertTriangle v-if="row.stalled" class="h-3 w-3" />
          <span v-else-if="row.status === 'running'" class="h-1.5 w-1.5 animate-pulse rounded-full bg-current" />
          {{ statusLabel(row) }}
        </span>
      </div>

      <button
        type="button"
        class="flex w-full items-start justify-between gap-2 text-left"
        :aria-expanded="row.runId != null && expandedRunId === row.runId"
        @click="row.runId && (expandedRunId = expandedRunId === row.runId ? null : row.runId)"
      >
        <span
          class="min-w-0 flex-1 break-words leading-relaxed"
          :class="row.stalled ? 'font-medium text-[#AD4E00]' : 'text-[#52525B]'"
          :title="row.step"
        >{{ row.step }}</span>
        <ChevronDown
          v-if="row.recentSteps.length"
          class="mt-0.5 h-3.5 w-3.5 shrink-0 text-[#A1A1AA] transition-transform"
          :class="row.runId != null && expandedRunId === row.runId ? 'rotate-180' : ''"
        />
      </button>

      <div v-if="row.runId && expandedRunId === row.runId && row.recentSteps.length" class="max-h-28 space-y-0.5 overflow-y-auto rounded-lg bg-[#FAFAFB] p-2 text-[11px] text-[#8A8A93] feishu-scroll">
        <div v-for="step in row.recentSteps" :key="step.id" class="flex items-center justify-between gap-2">
          <span class="truncate">{{ step.step_no }}. {{ stepText(step) }}</span>
          <span class="shrink-0 text-[10px]">{{ stepKindLabel(step.kind) }}</span>
        </div>
      </div>

      <div class="flex items-center justify-between gap-2">
        <span class="inline-flex min-w-0 items-center gap-1.5 text-[11px] text-[#8A8A93]">
          <span v-if="row.elapsed !== null" class="font-mono tabular-nums">{{ formatLiveElapsed(row.elapsed) }}</span>
          <span v-if="siteLabel(row)" class="truncate rounded bg-[#FFF3E0] px-1.5 py-0.5 text-[10px] text-[#AD4E00] dark:bg-[#B45309]/20 dark:text-[#FBBF24]">
            {{ row.stalled ? $t('chat.0184') : '' }}{{ siteLabel(row) }}
          </span>
        </span>
        <span class="flex shrink-0 items-center gap-1.5">
          <button
            v-if="row.stalled || row.browserUrl"
            type="button"
            class="min-h-10 sm:min-h-0 inline-flex items-center gap-1 rounded-full bg-[#18181B] px-2 py-1 text-[11px] font-medium text-white"
            @click="emit('openVmScreen', row.agentId)"
          >
            <Monitor class="h-3 w-3" />{{ $t('chat.0185') }}
          </button>
          <button
            type="button"
            class="min-h-10 sm:min-h-0 rounded-full border border-[#E4E4E8] bg-white px-2 py-1 text-[11px] font-medium text-[#52525B] hover:border-[#FECACA] hover:bg-[#FEF2F2] hover:text-[#DC2626] disabled:opacity-50"
            :disabled="isStopping(row.agentId)"
            @click="stop(row.agentId)"
          >{{ isStopping(row.agentId) ? $t('chat.0186') : $t('chat.0187') }}</button>
        </span>
      </div>
    </div>
  </section>
</template>
