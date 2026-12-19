<script setup lang="ts">import { t as i18nText } from '@/i18n'

import { computed, ref, watch } from 'vue'
import { Archive, Ban, ChevronDown, ChevronRight, Plus } from 'lucide-vue-next'
import { taskApi } from '@/api/tasks'
import TaskContractCard from './TaskContractCard.vue'
import TaskEventTimeline from './TaskEventTimeline.vue'
import TaskCheckpointCard from './TaskCheckpointCard.vue'
import SchedulerInsightBar from './SchedulerInsightBar.vue'
import SchedulerOverviewPanel from './SchedulerOverviewPanel.vue'
import SkeletonList from '@/components/shared/SkeletonList.vue'
import type { AgentOut, TaskOut } from '@/types/muse'
import { agentStatusMeta, formatAgentOption, sortAgentsForAssignment } from '@/utils/chatComposer'
import { priorityMeta, runStatusLabel, stepKindLabel } from '@/utils/taskLabels'

const props = defineProps<{ tasks: TaskOut[]; agents: AgentOut[]; channelId?: number | null; loading?: boolean }>()
const emit = defineEmits<{
  (e: 'toast', payload: { text: string; tone: 'info' | 'success' | 'error' }): void
  (e: 'createTask'): void
  (e: 'cancelTask', taskId: number): void
  (e: 'reassignTask', payload: { taskId: number; agentId: number }): void
  (e: 'taskChanged'): void
}>()

type TaskFilter = 'all' | 'active' | 'review' | 'done' | 'ended'
const filterOptions = computed<Array<{ key: TaskFilter; label: string }>>(() => [
  { key: 'all', label: i18nText("agents.0104") },
  { key: 'active', label: i18nText("tasks.0057") },
  { key: 'review', label: i18nText("tasks.0414") },
  { key: 'done', label: i18nText("tasks.0236") },
  { key: 'ended', label: i18nText("tasks.0337") },
])
const statusFilter = ref<TaskFilter>('all')
const expandedTaskId = ref<number | null>(null)
const taskDetails = ref<Record<number, TaskOut>>({})
const showArchivedHub = ref(false)
const pending = ref('')
function matchesFilter(t: TaskOut, key: TaskFilter): boolean {
  if (key === 'all') return true
  if (key === 'active') return t.status === 'pending' || t.status === 'running' || t.status === 'rejected'
  if (key === 'review') return t.status === 'waiting_human'
  if (key === 'done') return t.status === 'done'
  return t.status === 'failed' || t.status === 'cancelled'
}
function filterCount(key: TaskFilter): number {
  return props.tasks.filter((t) => matchesFilter(t, key)).length
}
const filteredTasks = computed(() => props.tasks.filter((t) => matchesFilter(t, statusFilter.value)))
const activeHubTasks = computed(() => filteredTasks.value.filter((t) => ['pending', 'running', 'waiting_human', 'rejected'].includes(t.status)))
const archivedHubTasks = computed(() => filteredTasks.value.filter((t) => !['pending', 'running', 'waiting_human', 'rejected'].includes(t.status)))
const assignableAgents = computed(() => sortAgentsForAssignment(props.agents))

function hubStatusText(t: TaskOut): string {
  if (t.status === 'running') return i18nText("tasks.0338", { 0: t.progress })
  if (t.status === 'waiting_human' && t.review_mode === 'human') return i18nText("tasks.0336")
  const map: Record<TaskOut['status'], string> = { pending: i18nText("tasks.0058"), running: i18nText("tasks.0057"), waiting_human: i18nText("tasks.0414"), rejected: i18nText("tasks.0416"), done: i18nText("tasks.0236"), failed: i18nText("tasks.0339"), cancelled: i18nText("common.0005") }
  return map[t.status] || t.status
}
function toggleTask(taskId: number) {
  expandedTaskId.value = expandedTaskId.value === taskId ? null : taskId
}
const expandedSummary = computed(() => {
  const t = props.tasks.find((x) => x.id === expandedTaskId.value)
  return t ? `${t.id}:${t.status}:${t.progress}:${t.updated_at}` : ''
})
function loadTaskDetail(taskId: number) {
  taskApi.detail(taskId).then((d) => { taskDetails.value[taskId] = d }).catch(() => {})
}
watch(expandedSummary, (summary) => {
  if (!summary || expandedTaskId.value === null) return
  loadTaskDetail(expandedTaskId.value)
})
function agentHandle(id: number | null): string {
  return id ? `@${props.agents.find((a) => a.id === id)?.handle || id}` : i18nText("tasks.0042")
}
function badgeClass(status: TaskOut['status']): string {
  if (status === 'running') return 'bg-[#18181B] text-white'
  if (status === 'waiting_human') return 'bg-[#F4F4F5] text-[#111113] ring-1 ring-[#EAEAEF]'
  if (status === 'failed' || status === 'cancelled') return 'bg-[#F4F4F5] text-[#8A8A93]'
  if (status === 'done') return 'bg-[#F4F4F5] text-[#52525B]'
  return 'bg-[#F4F4F5] text-[#52525B]'
}
async function reviewTask(taskId: number, payload: { action: 'approve' | 'reject'; note: string; checked: number[] }) {
  if (pending.value) return
  pending.value = `review-${taskId}`
  try {
    await taskApi.review(taskId, { action: payload.action, note: payload.note })
    taskDetails.value[taskId] = await taskApi.detail(taskId)
    emit('toast', { text: payload.action === 'approve' ? i18nText("tasks.0340", { 0: taskId }) : i18nText("tasks.0341", { 0: taskId }), tone: 'success' })
    emit('taskChanged')
  } catch (error) {
    emit('toast', { text: error instanceof Error ? error.message : i18nText("tasks.0342"), tone: 'error' })
  } finally {
    pending.value = ''
  }
}
async function requeueTask(task: TaskOut) {
  if (pending.value) return
  pending.value = `requeue-${task.id}`
  try {
    await taskApi.requeue(task.id, {})
    taskDetails.value[task.id] = await taskApi.detail(task.id)
    emit('toast', { text: i18nText("tasks.0343", { 0: task.id }), tone: 'success' })
    emit('taskChanged')
  } catch (error) {
    emit('toast', { text: error instanceof Error ? error.message : i18nText("tasks.0344"), tone: 'error' })
  } finally {
    pending.value = ''
  }
}
function markPending(key: string): boolean {
  if (pending.value) return false
  pending.value = key
  window.setTimeout(() => { if (pending.value === key) pending.value = '' }, 4000)
  return true
}
function cancelTask(taskId: number) {
  if (!markPending(`cancel-${taskId}`)) return
  emit('cancelTask', taskId)
}
function reassignTask(taskId: number, event: Event) {
  const select = event.target as HTMLSelectElement
  const agentId = Number(select.value)
  select.value = ''
  if (!agentId || !markPending(`reassign-${taskId}`)) return
  emit('reassignTask', { taskId, agentId })
}
</script>

<template>
  <div class="flex-1 overflow-y-auto feishu-scroll p-3 space-y-3 text-xs">
    <div class="flex items-center justify-between gap-2">
      <span class="text-[12.5px] font-semibold text-[#111113]">{{ $t('tasks.0345') }}{{ filteredTasks.length }})</span>
      <button class="h-10 sm:h-8 px-2.5 rounded-xl bg-[#18181B] hover:bg-[#27272A] text-white text-[11px] font-medium pressable inline-flex items-center gap-1" @click="emit('createTask')"><Plus class="w-3.5 h-3.5" />{{ $t('chat.0177') }}</button>
    </div>
    <SchedulerInsightBar v-if="channelId" :channel-id="channelId" @changed="emit('taskChanged')" />
    <SchedulerOverviewPanel :channel-id="channelId" />
    <div class="flex items-center gap-1 overflow-x-auto no-scrollbar pb-0.5" role="tablist" :aria-label="$t('common.7529')">
      <button v-for="opt in filterOptions" :key="opt.key" type="button" role="tab" :aria-selected="statusFilter === opt.key" class="shrink-0 h-10 sm:h-8 px-2.5 rounded-full border text-[11px] whitespace-nowrap pressable" :class="statusFilter === opt.key ? 'border-[#18181B] bg-[#18181B] text-white' : 'border-[#EAEAEF] bg-white text-[#52525B] hover:border-[#C7C7D1]'" @click="statusFilter = opt.key">{{ opt.label }} <span class="tabular-nums opacity-70">{{ filterCount(opt.key) }}</span></button>
    </div>

    <SkeletonList v-if="loading" :rows="6" />
    <div v-else-if="filteredTasks.length === 0" class="py-10 text-center text-[11.5px] text-[#8A8A93]">{{ statusFilter === 'all' ? $t('tasks.0346') : $t('tasks.0347') }}</div>
    <div v-for="t in activeHubTasks" :key="t.id" class="p-3 rounded-2xl border border-[#EAEAEF] hover:border-[#C7C7D1] bg-white transition-[border-color,box-shadow] space-y-2">
      <div class="flex items-center justify-between gap-2 cursor-pointer" @click="toggleTask(t.id)">
        <span class="font-medium text-[#111113] text-[13px] truncate flex items-center gap-1">
          <ChevronDown v-if="expandedTaskId === t.id" class="w-3.5 h-3.5 text-[#8A8A93] shrink-0" /><ChevronRight v-else class="w-3.5 h-3.5 text-[#8A8A93] shrink-0" />
          #{{ t.id }} {{ t.title }}
        </span>
        <span class="px-1.5 py-0.5 rounded-md font-medium shrink-0 whitespace-nowrap" :class="badgeClass(t.status)">{{ hubStatusText(t) }}</span>
      </div>
      <div class="w-full h-1 rounded-full bg-[#EAEAEF] overflow-hidden"><div class="h-full rounded-full bg-[#18181B] transition-all" :style="{ width: Math.max(4, t.progress) + '%' }" /></div>
      <div class="flex items-center justify-between text-[#8A8A93] whitespace-nowrap"><span>{{ $t('tasks.0348') }}{{ agentHandle(t.assignee_agent_id) }}</span><span class="px-1.5 py-0.5 rounded-md font-medium" :class="priorityMeta(t.priority).badgeClass">{{ priorityMeta(t.priority).label }}</span></div>
      <div v-if="t.current_step" class="text-[#52525B] truncate">{{ t.current_step }}</div>
      <div v-if="expandedTaskId === t.id" class="pt-2 border-t border-[#EAEAEF] space-y-2">
        <TaskContractCard v-if="taskDetails[t.id]" :task="taskDetails[t.id]" @review="reviewTask(t.id, $event)" />
        <TaskCheckpointCard v-if="taskDetails[t.id]" :task="taskDetails[t.id]" />
        <div v-for="run in taskDetails[t.id]?.agent_runs || []" :key="run.id" class="space-y-1 text-[11px] text-[#52525B]">
          <div class="font-medium text-[#111113]">Run #{{ run.id }} · {{ agentHandle(run.agent_id) }}（{{ runStatusLabel(run.status) }}）</div>
          <div v-for="step in run.steps" :key="step.id" class="flex justify-between gap-2 pl-2"><span class="truncate">{{ step.step_no }}. {{ stepKindLabel(step.kind) }}</span><span class="text-[#8A8A93] truncate max-w-[140px]">{{ step.detail.current_step || step.detail.status || 'ok' }}</span></div>
        </div>
        <TaskEventTimeline v-if="taskDetails[t.id]?.events?.length" :events="taskDetails[t.id]?.events || []" />
        <div class="flex items-center gap-1.5 pt-1">
          <select class="flex-1 min-h-[40px] sm:min-h-0 text-[16px] sm:text-[11px] border border-[#EAEAEF] rounded-lg px-1.5 py-1 bg-white text-[#111113] disabled:opacity-50 disabled:cursor-not-allowed" value="" :disabled="pending === `reassign-${t.id}`" @change="reassignTask(t.id, $event)">
            <option :value="''" disabled selected>{{ $t('tasks.0349') }}</option>
            <option v-for="a in assignableAgents" :key="a.id" :value="a.id" :disabled="a.id === t.assignee_agent_id || agentStatusMeta(a.status).unavailable">{{ formatAgentOption(a) }}</option>
          </select>
          <button :title="$t('common.7651')" class="min-h-[40px] px-2 rounded-lg border border-[#EAEAEF] text-[#52525B] hover:text-[#111113] hover:border-[#C7C7D1] flex items-center gap-1 shrink-0 disabled:opacity-50 disabled:cursor-not-allowed" :disabled="pending === `cancel-${t.id}`" @click="cancelTask(t.id)"><Ban class="w-3 h-3" />{{ pending === `cancel-${t.id}` ? $t('tasks.0350') : $t('agents.0048') }}</button>
        </div>
      </div>
    </div>

    <div v-if="archivedHubTasks.length > 0" class="rounded-lg border border-[#EAEAEF] bg-white overflow-hidden">
      <button class="w-full min-h-[40px] px-2.5 py-2 flex items-center justify-between text-[11px] text-[#52525B] hover:text-[#111113]" @click="showArchivedHub = !showArchivedHub">
        <span class="flex items-center gap-1"><ChevronDown v-if="showArchivedHub" class="w-3 h-3" /><ChevronRight v-else class="w-3 h-3" /><Archive class="w-3 h-3" />{{ $t('tasks.0351') }}{{ archivedHubTasks.length }})</span>
        <span class="text-[10px] text-[#8A8A93]">{{ showArchivedHub ? $t('agents.0676') : $t('tasks.0352') }}</span>
      </button>
      <div v-if="showArchivedHub" class="px-2.5 pb-2.5 space-y-1.5 border-t border-[#EAEAEF] pt-2">
        <div v-for="t in archivedHubTasks" :key="'h-' + t.id" class="p-2 rounded bg-white border border-[#EAEAEF] space-y-1 opacity-85">
          <div class="flex items-center justify-between gap-2"><span class="font-medium text-[#52525B] truncate">#{{ t.id }} {{ t.title }}</span><span class="px-1.5 py-0.5 rounded text-[10px] shrink-0" :class="badgeClass(t.status)">{{ hubStatusText(t) }}</span></div>
          <div class="text-[10px] text-[#8A8A93] flex items-center justify-between gap-2"><span>{{ agentHandle(t.assignee_agent_id) }}</span><div class="flex items-center gap-1.5"><span>{{ t.current_step || '' }}</span><button v-if="t.status === 'failed' || t.status === 'cancelled'" class="min-h-[40px] px-2 rounded-lg border border-[#EAEAEF] text-[#52525B] hover:bg-[#F4F4F5] disabled:opacity-50 disabled:cursor-not-allowed" :disabled="pending === `requeue-${t.id}`" @click="requeueTask(t)">{{ pending === `requeue-${t.id}` ? $t('tasks.0353') : $t('tasks.0354') }}</button></div></div>
        </div>
      </div>
    </div>
  </div>
</template>
