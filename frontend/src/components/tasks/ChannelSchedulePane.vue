<script setup lang="ts">import { t as i18nText } from '@/i18n'

import { computed, onUnmounted, ref } from 'vue'
import { useVisibilityPoll } from '@/composables/useVisibilityPoll'
import { Archive, ChevronDown, ChevronRight, Clock, Pause, Play, RefreshCw, Trash2 } from 'lucide-vue-next'
import ScheduledJobsSection from './ScheduledJobsSection.vue'
import { describeScheduleKey } from './cronReadable'
import type { AgentOut, ChannelOut, MuseNativeTaskOut } from '@/types/muse'

const props = defineProps<{
  channelId: number | null
  museNativeTasks: MuseNativeTaskOut[]
  museNativeLoading: boolean
  agents: AgentOut[]
  channels: ChannelOut[]
}>()

// Batch A removes native schedules from the channel rail; keep the code
// below for the next batch, which moves it into the agent detail view.
const SHOW_NATIVE_SCHEDULES = false

const emit = defineEmits<{
  (e: 'toast', payload: { text: string; tone: 'info' | 'success' | 'error' }): void
  (e: 'countChange', count: number): void
  (e: 'refreshMuseTasks'): void
  (e: 'controlMuseTask', payload: { agentId: number; jobId: string; action: 'pause' | 'resume' | 'run' | 'delete' }): void
  (e: 'clearExpiredMuseTasks', items: Array<{ agentId: number; jobId: string }>): void
}>()

const nowMs = ref(Date.now())
let busyTimer: number | null = null
onUnmounted(() => {
  if (busyTimer !== null) window.clearTimeout(busyTimer)
})
useVisibilityPoll(() => { nowMs.value = Date.now() }, 30000)
const showArchivedNative = ref(false)
const busyKey = ref('')

function control(mt: MuseNativeTaskOut, action: 'pause' | 'resume' | 'run' | 'delete') {
  if (busyKey.value) return
  const key = `${mt.agent_id}:${mt.job_id}:${action}`
  busyKey.value = key
  emit('controlMuseTask', { agentId: mt.agent_id, jobId: mt.job_id, action })
  if (busyTimer !== null) window.clearTimeout(busyTimer)
  busyTimer = window.setTimeout(() => { busyKey.value = '' }, 1200)
}

function nativeTaskStatus(mt: MuseNativeTaskOut): { label: string; cls: string; expired: boolean } {
  if (!mt.enabled) return { label: i18nText("tasks.0126"), cls: 'bg-[#F4F4F5] text-[#8A8A93]', expired: false }
  const isOnce = mt.schedule_key.startsWith('runonce')
  const targetMs = mt.next_run_at_utc ? mt.next_run_at_utc * 1000 : null
  if (isOnce && (!targetMs || targetMs <= nowMs.value)) return { label: i18nText("tasks.0127"), cls: 'bg-[#F4F4F5] text-[#52525B]', expired: true }
  if (targetMs && targetMs <= nowMs.value) return { label: i18nText("common.0014"), cls: 'bg-[#F4F4F5] text-[#52525B]', expired: true }
  return { label: isOnce ? i18nText("tasks.0128") : i18nText("tasks.0129"), cls: 'bg-[#F4F4F5] text-[#111113] ring-1 ring-[#EAEAEF]', expired: false }
}
const activeNativeTasks = computed(() => props.museNativeTasks.filter((m) => m.enabled && !nativeTaskStatus(m).expired))
const archivedNativeTasks = computed(() => props.museNativeTasks.filter((m) => !m.enabled || nativeTaskStatus(m).expired))
const expiredNativeTasks = computed(() => props.museNativeTasks.filter((m) => nativeTaskStatus(m).expired))

function formatNextRun(mt: MuseNativeTaskOut): string {
  if (!mt.next_run_at_utc) return mt.schedule_key.startsWith('runonce') ? i18nText("tasks.0130") : i18nText("tasks.0046")
  const targetMs = mt.next_run_at_utc * 1000
  const diffMin = Math.round((targetMs - nowMs.value) / 60000)
  const d = new Date(targetMs)
  const hhmm = `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
  const md = `${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
  if (diffMin <= 0) return i18nText("tasks.0131", { 0: Math.abs(diffMin), "1": md, "2": hhmm })
  if (diffMin < 60) return i18nText("tasks.0132", { 0: diffMin, "1": hhmm })
  if (diffMin < 1440) return i18nText("tasks.0133", { 0: Math.floor(diffMin / 60), "1": hhmm })
  return i18nText("tasks.0134", { 0: md, "1": hhmm })
}
</script>

<template>
  <div class="flex-1 overflow-y-auto feishu-scroll p-3 space-y-3 text-xs">
    <ScheduledJobsSection :channel-id="channelId" :agents="agents" :channels="channels" @toast="emit('toast', $event)" @count-change="emit('countChange', $event)" />
    <div v-if="SHOW_NATIVE_SCHEDULES" class="space-y-2">
      <div class="flex items-center justify-between text-[11px] text-[#52525B] px-0.5">
        <span class="font-semibold text-[#111113]">{{ $t('tasks.0135') }}{{ activeNativeTasks.length }})</span>
        <button class="inline-flex items-center gap-1 min-h-[40px] sm:min-h-0 text-[#52525B] hover:text-[#111113] min-w-0" :disabled="museNativeLoading" @click="emit('refreshMuseTasks')">
          <RefreshCw class="w-3 h-3" :class="{ 'animate-spin': museNativeLoading }" />{{ $t('tasks.0136') }}</button>
      </div>
      <div v-if="!activeNativeTasks.length && !archivedNativeTasks.length" class="py-6 text-center text-[#8A8A93]">{{ $t('tasks.0137') }}</div>
      <div v-for="mt in activeNativeTasks" :key="mt.agent_id + '-' + mt.job_id" class="p-2.5 rounded-xl border border-[#EAEAEF] bg-white space-y-1.5">
        <div class="flex items-start justify-between gap-2">
          <span class="font-medium text-[#111113] leading-snug break-words">{{ mt.title }}</span>
          <span class="px-1.5 py-0.5 rounded text-[10px] font-medium shrink-0" :class="nativeTaskStatus(mt).cls">{{ nativeTaskStatus(mt).label }}</span>
        </div>
        <div class="flex items-center justify-between text-[11px] text-[#52525B] gap-2">
          <span class="px-1.5 py-0.5 rounded bg-[#F4F4F5] text-[#52525B] font-medium">@{{ mt.agent_handle }}</span>
          <span class="inline-flex items-center gap-1 text-[#8A8A93] truncate"><Clock class="w-3 h-3 shrink-0" />{{ describeScheduleKey(mt.schedule_key) }} · {{ formatNextRun(mt) }}</span>
        </div>
        <div class="flex items-center gap-1.5 pt-0.5 text-[11px]">
          <button :disabled="!!busyKey" class="min-h-[40px] sm:min-h-0 px-2 py-0.5 rounded border border-[#EAEAEF] bg-white pressable hover:border-[#C7C7D1] hover:text-[#111113] disabled:opacity-50 inline-flex items-center gap-1" @click="control(mt, 'pause')"><Pause class="w-3 h-3" />{{ busyKey === `${mt.agent_id}:${mt.job_id}:pause` ? $t('tasks.0138') : $t('tasks.0139') }}</button>
          <button :disabled="!!busyKey" class="min-h-[40px] sm:min-h-0 px-2 py-0.5 rounded border border-[#EAEAEF] bg-white pressable hover:border-[#C7C7D1] hover:text-[#111113] disabled:opacity-50" @click="control(mt, 'run')">{{ busyKey === `${mt.agent_id}:${mt.job_id}:run` ? $t('tasks.0140') : $t('tasks.0012') }}</button>
          <button :title="$t('agents.0270')" :disabled="!!busyKey" class="ml-auto w-10 h-10 sm:w-8 sm:h-8 rounded-lg pressable text-[#8A8A93] hover:text-[#111113] hover:bg-[#F4F4F5] disabled:opacity-50 flex items-center justify-center" @click="control(mt, 'delete')" :aria-label="$t('agents.0270')"><Trash2 class="w-3 h-3" /></button>
        </div>
      </div>
      <div v-if="archivedNativeTasks.length > 0" class="rounded-lg border border-[#EAEAEF] bg-[#F7F7F8] overflow-hidden">
        <div class="px-2.5 py-1.5 flex items-center justify-between gap-2 text-[11px] text-[#52525B]">
          <button class="flex items-center gap-1 min-h-[40px] hover:text-[#111113]" @click="showArchivedNative = !showArchivedNative">
            <ChevronDown v-if="showArchivedNative" class="w-3 h-3" /><ChevronRight v-else class="w-3 h-3" /><Archive class="w-3 h-3" /><span>{{ $t('tasks.0141') }}{{ archivedNativeTasks.length }})</span>
          </button>
          <button v-if="expiredNativeTasks.length > 0" class="min-h-[40px] text-[10px] text-[#52525B] hover:text-[#111113] hover:underline shrink-0" @click="emit('clearExpiredMuseTasks', expiredNativeTasks.map((m) => ({ agentId: m.agent_id, jobId: m.job_id })))">{{ $t('tasks.0142') }}</button>
        </div>
        <div v-if="showArchivedNative" class="px-2.5 pb-2 space-y-1.5 border-t border-[#EAEAEF] pt-2">
          <div v-for="mt in archivedNativeTasks" :key="'a-' + mt.agent_id + '-' + mt.job_id" class="p-2 rounded bg-white border border-[#EAEAEF] space-y-1 opacity-85">
            <div class="flex items-start justify-between gap-1.5"><span class="text-[#52525B] leading-snug break-words">{{ mt.title }}</span><span class="px-1 py-0.5 rounded text-[10px] shrink-0" :class="nativeTaskStatus(mt).cls">{{ nativeTaskStatus(mt).label }}</span></div>
            <div class="flex items-center justify-between text-[10px] text-[#8A8A93]"><span>@{{ mt.agent_handle }} · {{ describeScheduleKey(mt.schedule_key) }} · {{ formatNextRun(mt) }}</span><div class="flex items-center gap-1"><button v-if="!mt.enabled" class="min-h-[40px] px-1 text-[#52525B] hover:text-[#111113] hover:underline inline-flex items-center gap-0.5" @click="control(mt, 'resume')"><Play class="w-2.5 h-2.5" />{{ $t('tasks.0143') }}</button><button :title="$t('agents.0270')" class="min-h-[40px] min-w-[40px] hover:text-[#111113] flex items-center justify-center" @click="control(mt, 'delete')" :aria-label="$t('agents.0270')"><Trash2 class="w-3 h-3" /></button></div></div>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>
