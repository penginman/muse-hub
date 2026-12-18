<script setup lang="ts">import { t as i18nText } from '@/i18n'

import { computed, ref, watch } from 'vue'
import { AlarmClock, ChevronDown, Loader2, Plus, Play, Pause, Trash2, Zap } from 'lucide-vue-next'
import { scheduledJobApi } from '@/api/scheduled-jobs'
import { taskApi } from '@/api/tasks'
import { ApiError } from '@/api/client'
import { describeJobSchedule, formatDateTime } from './cronReadable'
import type { AgentOut, ChannelOut, ScheduledJobOut } from '@/types/muse'

const props = defineProps<{ channelId: number | null; agents: AgentOut[]; channels: ChannelOut[] }>()
const emit = defineEmits<{
  (e: 'toast', payload: { text: string; tone: 'info' | 'success' | 'error' }): void
  (e: 'countChange', count: number): void
}>()

const jobs = ref<ScheduledJobOut[]>([])
const loading = ref(false)
const formOpen = ref(false)
const creating = ref(false)
const busyJob = ref<{ id: number; action: 'toggle' | 'run' | 'remove' } | null>(null)
const expandedErrorId = ref<number | null>(null)
const title = ref('')
const prompt = ref('')
const targetAgentId = ref<number | ''>('')
const scheduleType = ref<'once' | 'interval' | 'daily'>('once')
const delaySeconds = ref(60)
const intervalSeconds = ref(300)
const dailyTime = ref('09:00')
const destinationType = ref<'main' | 'dm' | 'group'>('main')
const destinationChannelId = ref<number | ''>('')
const groupChannels = computed(() => {
  const agentId = Number(targetAgentId.value) || 0
  return props.channels.filter((c) => c.channel_type === 'group' && (!agentId || c.members.some((m) => m.agent_id === agentId)))
})

async function loadJobs() {
  if (!props.channelId) { jobs.value = []; return }
  loading.value = true
  try {
    const res = await scheduledJobApi.list(props.channelId)
    jobs.value = res.items || []
  } catch {
    jobs.value = []
  } finally {
    loading.value = false
  }
}

async function chooseQuotaAgent() {
  if (!props.channelId) return
  try {
    const preview = await taskApi.dispatchPreview({ channel_id: props.channelId, required_tags: [] })
    if (!preview.recommended_agent_id) {
      emit('toast', { text: i18nText("tasks.0258"), tone: 'info' })
      return
    }
    targetAgentId.value = preview.recommended_agent_id
    const best = preview.candidates.find((c) => c.agent_id === preview.recommended_agent_id)
    emit('toast', { text: i18nText("tasks.0260", { 0: best?.handle || preview.recommended_agent_id, "1": best?.reasons?.[0] || i18nText("tasks.0259") }), tone: 'success' })
  } catch (err) {
    emit('toast', { text: err instanceof ApiError ? err.message : i18nText("tasks.0261"), tone: 'error' })
  }
}

async function createJob() {
  if (!props.channelId || creating.value || !title.value.trim() || !prompt.value.trim()) return
  if (destinationType.value === 'dm' && !targetAgentId.value) {
    emit('toast', { text: i18nText("tasks.0262"), tone: 'error' }); return
  }
  if (destinationType.value === 'group' && !destinationChannelId.value) {
    emit('toast', { text: i18nText("tasks.0263"), tone: 'error' }); return
  }
  const body: Record<string, unknown> = {
    channel_id: props.channelId,
    target_agent_id: targetAgentId.value || null,
    destination_type: destinationType.value,
    title: title.value.trim(),
    prompt: prompt.value.trim(),
    schedule_type: scheduleType.value,
    timezone: 'Asia/Shanghai',
  }
  if (destinationType.value === 'group') body.destination_channel_id = Number(destinationChannelId.value)
  if (scheduleType.value === 'once') body.delay_seconds = Math.max(0, Number(delaySeconds.value) || 0)
  else if (scheduleType.value === 'interval') body.interval_seconds = Math.max(10, Number(intervalSeconds.value) || 60)
  else body.daily_time = dailyTime.value.trim()
  creating.value = true
  try {
    const created = await scheduledJobApi.create(body)
    jobs.value = [created, ...jobs.value]
    title.value = ''; prompt.value = ''; formOpen.value = false
    destinationType.value = 'main'; destinationChannelId.value = ''
    emit('toast', { text: i18nText("tasks.0264"), tone: 'success' })
  } catch (err) {
    emit('toast', { text: err instanceof ApiError ? err.message : i18nText("tasks.0265"), tone: 'error' })
  } finally {
    creating.value = false
  }
}

function patchJob(id: number, updated: ScheduledJobOut) {
  const index = jobs.value.findIndex((item) => item.id === id)
  if (index >= 0) jobs.value[index] = updated
}

async function toggleEnabled(job: ScheduledJobOut) {
  if (busyJob.value) return
  busyJob.value = { id: job.id, action: 'toggle' }
  try {
    const updated = await scheduledJobApi.update(job.id, { enabled: !job.enabled })
    patchJob(job.id, updated)
    emit('toast', { text: updated.enabled ? i18nText("tasks.0266", { 0: updated.title }) : i18nText("tasks.0267", { 0: updated.title }), tone: 'success' })
  } catch (err) {
    emit('toast', { text: err instanceof ApiError ? err.message : i18nText("tasks.0268"), tone: 'error' })
  } finally {
    busyJob.value = null
  }
}

async function runNow(job: ScheduledJobOut) {
  if (busyJob.value) return
  busyJob.value = { id: job.id, action: 'run' }
  try {
    const updated = await scheduledJobApi.runNow(job.id)
    patchJob(job.id, updated)
    emit('toast', { text: i18nText("tasks.0269", { 0: job.title }), tone: 'success' })
  } catch (err) {
    emit('toast', { text: err instanceof ApiError ? err.message : i18nText("common.0004"), tone: 'error' })
  } finally {
    busyJob.value = null
  }
}

async function removeJob(job: ScheduledJobOut) {
  if (busyJob.value) return
  busyJob.value = { id: job.id, action: 'remove' }
  try {
    await scheduledJobApi.remove(job.id)
    jobs.value = jobs.value.filter((item) => item.id !== job.id)
    emit('toast', { text: i18nText("tasks.0270", { 0: job.title }), tone: 'success' })
  } catch (err) {
    emit('toast', { text: err instanceof ApiError ? err.message : i18nText("agents.0004"), tone: 'error' })
  } finally {
    busyJob.value = null
  }
}

function channelName(id: number | null | undefined): string {
  return props.channels.find((c) => c.id === id)?.name || i18nText("tasks.0271")
}

function destinationLabel(job: ScheduledJobOut): string {
  if (job.destination_type === 'dm') return i18nText("tasks.0272")
  if (job.destination_type === 'group') return i18nText("tasks.0273", { 0: channelName(job.destination_channel_id) })
  return i18nText("tasks.0274", { 0: channelName(job.channel_id) })
}

function toggleError(id: number) {
  expandedErrorId.value = expandedErrorId.value === id ? null : id
}

watch(() => props.channelId, loadJobs, { immediate: true })
watch(jobs, (list) => emit('countChange', list.filter((job) => job.enabled).length))
</script>

<template>
  <div class="space-y-2 pb-2 border-b border-[#EAEAEF]">
    <div class="flex items-center justify-between text-[11px] px-0.5">
      <span class="font-semibold text-[#111113] inline-flex items-center gap-1">
        <AlarmClock class="w-3.5 h-3.5 text-[#111113]" />{{ $t('tasks.0275') }}{{ jobs.filter((j) => j.enabled).length }})
      </span>
      <button class="min-h-[40px] sm:min-h-0 text-[#52525B] hover:text-[#111113] hover:underline inline-flex items-center gap-0.5 font-medium" @click="formOpen = !formOpen">
        <Plus class="w-3 h-3" />{{ formOpen ? $t('agents.0676') : $t('tasks.0276') }}
      </button>
    </div>

    <form v-if="formOpen" class="p-2.5 rounded-lg border border-[#EAEAEF] bg-[#F7F7F8] space-y-2 text-[11px]" @submit.prevent="createJob">
      <input v-model="title" required :placeholder="$t('tasks.0402')" class="w-full min-h-[40px] sm:min-h-0 px-2 py-1.5 rounded border border-[#EAEAEF] bg-white text-[16px] sm:text-[11px]" />
      <textarea v-model="prompt" required rows="2" :placeholder="$t('tasks.0403')" class="w-full px-2 py-1.5 rounded border border-[#EAEAEF] bg-white resize-none text-[16px] sm:text-[11px]" />
      <div class="grid grid-cols-2 gap-1.5">
        <select v-model="targetAgentId" class="min-h-[40px] sm:min-h-0 px-2 py-1 rounded border border-[#EAEAEF] bg-white text-[16px] sm:text-[11px]">
          <option value="">{{ $t('tasks.0277') }}</option>
          <option v-for="a in agents" :key="a.id" :value="a.id">{{ $t('tasks.0278') }}{{ a.handle }}</option>
        </select>
        <select v-model="scheduleType" class="min-h-[40px] sm:min-h-0 px-2 py-1 rounded border border-[#EAEAEF] bg-white text-[16px] sm:text-[11px]">
          <option value="once">{{ $t('tasks.0279') }}</option>
          <option value="interval">{{ $t('tasks.0280') }}</option>
          <option value="daily">{{ $t('tasks.0281') }}</option>
        </select>
      </div>
      <button type="button" class="w-full min-h-[40px] sm:min-h-0 px-2 py-1 rounded border border-[#EAEAEF] bg-white text-[#52525B] hover:border-[#C7C7D1] hover:text-[#111113]" @click="chooseQuotaAgent">{{ $t('tasks.0282') }}</button>
      <div class="grid grid-cols-2 gap-1.5">
        <select v-model="destinationType" class="min-h-[40px] sm:min-h-0 px-2 py-1 rounded border border-[#EAEAEF] bg-white text-[16px] sm:text-[11px]">
          <option value="main">{{ $t('tasks.0283') }}</option>
          <option value="dm">{{ $t('tasks.0284') }}</option>
          <option value="group">{{ $t('tasks.0285') }}</option>
        </select>
        <select v-if="destinationType === 'group'" v-model="destinationChannelId" class="min-h-[40px] sm:min-h-0 px-2 py-1 rounded border border-[#EAEAEF] bg-white text-[16px] sm:text-[11px]">
          <option value="">{{ $t('tasks.0286') }}</option>
          <option v-for="c in groupChannels" :key="c.id" :value="c.id">{{ c.name }}</option>
        </select>
        <span v-else class="px-2 py-1 text-[#8A8A93]">{{ destinationType === 'dm' ? $t('tasks.0287') : $t('tasks.0288') }}</span>
      </div>
      <div v-if="scheduleType === 'once'" class="flex items-center gap-1.5">
        <input v-model.number="delaySeconds" type="number" min="0" class="w-20 min-h-[40px] sm:min-h-0 px-2 py-1 rounded border border-[#EAEAEF] bg-white text-[16px] sm:text-[11px]" />
        <span class="text-[#52525B]">{{ $t('tasks.0289') }}</span>
        <button v-for="s in [10, 60, 300]" :key="s" type="button" class="min-h-[40px] sm:min-h-0 px-1.5 py-0.5 rounded bg-white border border-[#EAEAEF] hover:border-[#C7C7D1]" @click="delaySeconds = s">{{ s < 60 ? `${s}s` : `${s / 60}m` }}</button>
      </div>
      <div v-else-if="scheduleType === 'interval'" class="flex items-center gap-1.5">
        <span class="text-[#52525B]">{{ $t('tasks.0290') }}</span>
        <input v-model.number="intervalSeconds" type="number" min="10" class="w-20 min-h-[40px] sm:min-h-0 px-2 py-1 rounded border border-[#EAEAEF] bg-white text-[16px] sm:text-[11px]" />
        <span class="text-[#52525B]">{{ $t('tasks.0291') }}</span>
        <span class="text-[#8A8A93]">= {{ describeJobSchedule({ schedule_type: 'interval', daily_time: null, interval_seconds: intervalSeconds, next_run_at: null }) }}</span>
      </div>
      <div v-else class="flex items-center gap-1.5">
        <span class="text-[#52525B]">{{ $t('tasks.0292') }}</span>
        <input v-model="dailyTime" type="time" class="min-h-[40px] sm:min-h-0 px-2 py-1 rounded border border-[#EAEAEF] bg-white text-[16px] sm:text-[11px]" />
        <span class="text-[#8A8A93]">{{ $t('tasks.0293') }}{{ dailyTime }}</span>
      </div>
      <button type="submit" :disabled="creating" class="w-full min-h-[40px] py-1.5 rounded bg-[#18181B] hover:bg-[#27272A] disabled:opacity-50 disabled:cursor-not-allowed text-white font-medium">{{ creating ? $t('agents.0177') : $t('tasks.0294') }}</button>
    </form>

    <div v-for="j in jobs" :key="j.id" class="p-2.5 rounded-lg border border-[#EAEAEF] bg-white space-y-1">
      <div class="flex items-center justify-between gap-1.5">
        <span class="font-medium text-[#111113] truncate">{{ j.title }}</span>
        <span class="px-1.5 py-0.5 rounded text-[10px] shrink-0" :class="j.enabled ? 'bg-[#18181B] text-white' : 'bg-[#F4F4F5] text-[#8A8A93]'">{{ j.enabled ? $t('agents.0293') : (j.last_status === 'ok' ? $t('tasks.0236') : $t('tasks.0126')) }}</span>
      </div>
      <div class="flex items-center justify-between gap-2 text-[10px] text-[#8A8A93]">
        <span class="truncate">{{ describeJobSchedule(j) }} · {{ destinationLabel(j) }}</span>
        <div class="flex items-center gap-0.5 shrink-0">
          <button :title="$t('tasks.0012')" :disabled="busyJob?.id === j.id" class="w-10 h-10 sm:w-6 sm:h-6 flex items-center justify-center text-[#52525B] hover:text-[#111113] hover:bg-[#F4F4F5] rounded disabled:opacity-50 disabled:cursor-not-allowed" @click="runNow(j)" :aria-label="$t('tasks.0012')"><Loader2 v-if="busyJob?.id === j.id && busyJob.action === 'run'" class="w-3 h-3 animate-spin" /><Zap v-else class="w-3 h-3" /></button>
          <button :title="j.enabled ? $t('tasks.0139') : $t('tasks.0295')" :aria-label="j.enabled ? $t('tasks.0296') : $t('tasks.0297')" :aria-checked="j.enabled" role="switch" :disabled="busyJob?.id === j.id" class="w-10 h-10 sm:w-6 sm:h-6 flex items-center justify-center text-[#52525B] hover:text-[#111113] hover:bg-[#F4F4F5] rounded disabled:opacity-50 disabled:cursor-not-allowed" @click="toggleEnabled(j)">
            <Loader2 v-if="busyJob?.id === j.id && busyJob.action === 'toggle'" class="w-3 h-3 animate-spin" /><Pause v-else-if="j.enabled" class="w-3 h-3" /><Play v-else class="w-3 h-3" />
          </button>
          <button :title="$t('agents.0270')" :disabled="busyJob?.id === j.id" class="w-10 h-10 sm:w-6 sm:h-6 flex items-center justify-center text-[#8A8A93] hover:text-[#111113] hover:bg-[#F4F4F5] rounded disabled:opacity-50 disabled:cursor-not-allowed" @click="removeJob(j)" :aria-label="$t('agents.0270')"><Loader2 v-if="busyJob?.id === j.id && busyJob.action === 'remove'" class="w-3 h-3 animate-spin" /><Trash2 v-else class="w-3 h-3" /></button>
        </div>
      </div>
      <div class="flex items-center gap-2 flex-wrap text-[10px] text-[#8A8A93]">
        <span>{{ $t('tasks.0298') }}{{ j.next_run_at ? formatDateTime(j.next_run_at) : '—' }}</span>
        <span v-if="j.last_run_at">{{ $t('tasks.0299') }}{{ formatDateTime(j.last_run_at) }} · <span :class="j.last_status === 'error' ? 'text-[#B42318]' : 'text-[#52525B]'">{{ j.last_status === 'error' ? $t('agents.0180') : $t('tasks.0237') }}</span></span>
        <span v-else>{{ $t('tasks.0300') }}</span>
        <button v-if="j.last_status === 'error' && j.last_error" type="button" class="inline-flex items-center gap-0.5 text-[#52525B] hover:text-[#111113] underline underline-offset-2" @click="toggleError(j.id)">{{ expandedErrorId === j.id ? $t('tasks.0301') : $t('tasks.0302') }}<ChevronDown class="w-3 h-3 transition-transform" :class="expandedErrorId === j.id ? 'rotate-180' : ''" /></button>
      </div>
      <div v-if="expandedErrorId === j.id && j.last_error" class="text-[10px] text-[#52525B] bg-[#F7F7F8] border border-[#EAEAEF] px-2 py-1.5 rounded whitespace-pre-wrap break-words max-h-32 overflow-y-auto">{{ j.last_error }}</div>
    </div>
  </div>
</template>
