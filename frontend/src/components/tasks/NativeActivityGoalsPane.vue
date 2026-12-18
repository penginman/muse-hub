<script setup lang="ts">import { t as i18nText } from '@/i18n'

import { computed, ref, watch } from 'vue'
import { Activity, ChevronDown, Clock, Loader2, RefreshCw, RotateCcw, Target, Trash2, Users } from 'lucide-vue-next'
import {
  nativeOpsApi,
  type NativeActivityItem,
  type NativeGoalOut,
  type NativeSubagentItem,
} from '@/api/nativeOps'
import type { AgentOut } from '@/types/muse'
import { useNativeRealtimeRefresh } from '@/composables/useNativeRealtimeRefresh'
import GoalSuggestionsPane from './GoalSuggestionsPane.vue'

const props = defineProps<{ agents: AgentOut[]; channelId: number | null; fixedAgentId?: number | null }>()
const emit = defineEmits<{ (e: 'toast', payload: { text: string; tone: 'info' | 'success' | 'error' }): void }>()

const nativeAgents = computed(() =>
  props.agents.filter((agent) => agent.transport === 'muse_direct' && agent.has_muse_cookie),
)
const selectedAgentId = ref<number | null>(null)
useNativeRealtimeRefresh(selectedAgentId, () => { void loadAll() }, ['activity', 'tasks'])
const suggestGoal = ref<{ id: string; title: string } | null>(null)
const expandedGoalId = ref<string | null>(null)
const activity = ref<NativeActivityItem[]>([])
const subagents = ref<NativeSubagentItem[]>([])
const goals = ref<NativeGoalOut[]>([])
const loading = ref(false)
const goalsLoading = ref(false)
const resetting = ref(false)
const confirmGoalId = ref<string | null>(null)
const deletingGoalId = ref<string | null>(null)

watch(
  [nativeAgents, () => props.fixedAgentId],
  ([list, fixedAgentId]) => {
    if (fixedAgentId) {
      selectedAgentId.value = list.some((agent) => agent.id === fixedAgentId) ? fixedAgentId : null
    } else if (!list.some((agent) => agent.id === selectedAgentId.value)) {
      selectedAgentId.value = list[0]?.id ?? null
    }
  },
  { immediate: true },
)

watch(selectedAgentId, () => { void loadAll() }, { immediate: true })

async function loadAll(): Promise<void> {
  if (!selectedAgentId.value) {
    activity.value = []
    subagents.value = []
    goals.value = []
    return
  }
  await Promise.all([loadActivity(), loadGoals()])
}

async function loadActivity(): Promise<void> {
  const agentId = selectedAgentId.value
  if (!agentId) return
  loading.value = true
  try {
    const payload = await nativeOpsApi.activity(agentId, 30)
    if (selectedAgentId.value !== agentId) return
    activity.value = payload.activity || []
    subagents.value = payload.subagents?.items || []
  } catch (error) {
    emit('toast', { text: messageOf(error, i18nText("tasks.0227")), tone: 'error' })
  } finally {
    loading.value = false
  }
}

async function loadGoals(): Promise<void> {
  const agentId = selectedAgentId.value
  if (!agentId) return
  goalsLoading.value = true
  try {
    const items = await nativeOpsApi.goals(agentId)
    if (selectedAgentId.value !== agentId) return
    goals.value = items || []
  } catch (error) {
    emit('toast', { text: messageOf(error, i18nText("tasks.0228")), tone: 'error' })
  } finally {
    goalsLoading.value = false
  }
}

async function removeGoal(goal: NativeGoalOut): Promise<void> {
  if (!selectedAgentId.value) return
  if (confirmGoalId.value !== goal.id) {
    confirmGoalId.value = goal.id
    return
  }
  confirmGoalId.value = null
  deletingGoalId.value = goal.id
  try {
    await nativeOpsApi.deleteGoal(selectedAgentId.value, goal.id)
    emit('toast', { text: i18nText("tasks.0229"), tone: 'success' })
    if (expandedGoalId.value === goal.id) expandedGoalId.value = null
    await loadGoals()
  } catch (error) {
    emit('toast', { text: messageOf(error, i18nText("tasks.0230")), tone: 'error' })
  } finally {
    deletingGoalId.value = null
  }
}

async function resetSideChat(): Promise<void> {
  if (!props.channelId || !selectedAgentId.value) return
  resetting.value = true
  try {
    const result = await nativeOpsApi.resetSideChat(props.channelId, selectedAgentId.value)
    const text = result.archived_session_id ? i18nText("tasks.0231") : i18nText("tasks.0232")
    emit('toast', { text, tone: 'success' })
    await loadActivity()
  } catch (error) {
    emit('toast', { text: messageOf(error, i18nText("tasks.0233")), tone: 'error' })
  } finally {
    resetting.value = false
  }
}

function toggleGoal(id: string): void {
  expandedGoalId.value = expandedGoalId.value === id ? null : id
}

function messageOf(error: unknown, fallback: string): string {
  return error instanceof Error && error.message ? error.message : fallback
}

function formatTime(value: string | number | null): string {
  if (value === null || value === undefined || value === '') return ''
  const numeric = typeof value === 'number' ? value : Number(value)
  const ms = Number.isFinite(numeric) ? (numeric < 1e12 ? numeric * 1000 : numeric) : Date.parse(String(value))
  if (!Number.isFinite(ms)) return String(value)
  const d = new Date(ms)
  return `${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')} ${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
}

function statusClass(status: string): string {
  const key = (status || '').toLowerCase()
  if (['done', 'completed', 'success', 'active', 'working'].includes(key)) return 'bg-[#F4F4F5] text-[#111113]'
  if (['failed', 'error', 'blocked'].includes(key)) return 'bg-[#FEF3F2] text-[#B42318]'
  if (['running', 'pending', 'queued'].includes(key)) return 'bg-[#F4F4F5] text-[#52525B]'
  return 'bg-[#F7F7F8] text-[#8A8A93]'
}

function statusLabel(status: string): string {
  const map: Record<string, string> = {
    active: i18nText("tasks.0234"), working: i18nText("agents.0053"), running: i18nText("agents.0293"), pending: i18nText("tasks.0235"),
    queued: i18nText("tasks.0058"), done: i18nText("tasks.0236"), completed: i18nText("tasks.0236"), success: i18nText("tasks.0237"),
    paused: i18nText("tasks.0126"), failed: i18nText("agents.0180"), error: i18nText("agents.0105"), blocked: i18nText("tasks.0238"),
  }
  return map[(status || '').toLowerCase()] || status || i18nText("agents.0831")
}
</script>

<template>
  <div class="space-y-3">
    <p class="text-[11px] text-[#8A8A93] leading-relaxed">{{ $t('tasks.0239') }}</p>
    <div class="flex items-center gap-2" :class="fixedAgentId ? 'justify-end' : ''">
      <select v-if="!fixedAgentId" v-model="selectedAgentId" class="flex-1 min-w-0 min-h-[40px] px-2 py-1.5 rounded-lg border border-[#EAEAEF] bg-white text-[#111113] text-[16px] sm:text-xs outline-none focus:border-[#18181B]">
        <option :value="null" disabled>{{ $t('tasks.0240') }}</option>
        <option v-for="agent in nativeAgents" :key="agent.id" :value="agent.id">
          @{{ agent.handle }} · {{ agent.display_name }}
        </option>
      </select>
      <button class="w-10 h-10 rounded-lg border border-[#EAEAEF] bg-white pressable text-[#52525B] hover:text-[#111113] flex items-center justify-center disabled:opacity-50" :disabled="loading || goalsLoading || !selectedAgentId" :title="$t('agents.0162')" @click="loadAll" :aria-label="$t('agents.0162')">
        <RefreshCw class="w-3.5 h-3.5" :class="{ 'animate-spin': loading || goalsLoading }" />
      </button>
    </div>

    <div v-if="!nativeAgents.length || (fixedAgentId && !selectedAgentId)" class="py-8 text-center text-[#8A8A93]">{{ $t('tasks.0241') }}</div>

    <template v-else>
      <section class="rounded-xl border border-[#EAEAEF] bg-white card-shadow overflow-hidden">
        <div class="px-3 py-2 flex items-center justify-between border-b border-[#EAEAEF]">
          <span class="inline-flex items-center gap-1.5 font-semibold text-[#111113]"><Target class="w-3.5 h-3.5 text-[#111113]" />{{ $t('tasks.0242') }}{{ goals.length }})</span>
          <span class="text-[10px] text-[#8A8A93]">{{ $t('tasks.0243') }}</span>
        </div>
        <div v-if="goalsLoading" class="px-3 py-5 text-center text-[#8A8A93]"><Loader2 class="w-3.5 h-3.5 inline animate-spin mr-1" />{{ $t('agents.0487') }}</div>
        <div v-else-if="!goals.length" class="px-3 py-5 text-center text-[#8A8A93]">{{ $t('tasks.0244') }}</div>
        <div v-for="goal in goals" :key="goal.id" class="border-b border-[#EAEAEF] last:border-b-0">
          <button type="button" class="w-full px-3 py-2 min-h-[44px] flex items-start justify-between gap-2 text-left" :aria-expanded="expandedGoalId === goal.id" @click="toggleGoal(goal.id)">
            <span class="font-medium text-[#111113] leading-snug break-words">{{ goal.title }}</span>
            <span class="flex items-center gap-1 shrink-0">
              <span class="px-1.5 py-0.5 rounded text-[10px]" :class="statusClass(goal.status)">{{ statusLabel(goal.status) }}</span>
              <ChevronDown class="w-3.5 h-3.5 text-[#8A8A93] transition-transform" :class="expandedGoalId === goal.id ? 'rotate-180' : ''" />
            </span>
          </button>
          <div class="px-3 pb-2 flex items-center gap-1 text-[10px] text-[#8A8A93]">
            <Clock class="w-3 h-3 shrink-0" />{{ goal.schedule || $t('tasks.0046') }}<template v-if="formatTime(goal.updated_at)"> · {{ formatTime(goal.updated_at) }}</template>
          </div>
          <div v-if="expandedGoalId === goal.id" class="mx-3 mb-2 rounded-lg border border-[#EAEAEF] bg-[#F7F7F8] p-2 space-y-1.5">
            <p v-if="goal.subtitle" class="text-[11px] text-[#52525B] break-words">{{ goal.subtitle }}</p>
            <dl class="grid grid-cols-[auto_1fr] gap-x-2 gap-y-0.5 text-[10px]">
              <dt class="text-[#8A8A93]">{{ $t('tasks.0245') }}</dt><dd class="text-[#52525B] font-mono break-all">{{ goal.id }}</dd>
              <dt class="text-[#8A8A93]">{{ $t('tasks.0246') }}</dt><dd class="text-[#52525B]">{{ statusLabel(goal.status) }}</dd>
              <dt class="text-[#8A8A93]">{{ $t('tasks.0247') }}</dt><dd class="text-[#52525B]">{{ goal.schedule || $t('tasks.0046') }}</dd>
              <dt class="text-[#8A8A93]">{{ $t('tasks.0248') }}</dt><dd class="text-[#52525B]">{{ formatTime(goal.updated_at) || '—' }}</dd>
            </dl>
            <div class="flex items-center gap-1.5 pt-0.5">
              <template v-if="confirmGoalId === goal.id">
                <button class="min-h-[40px] sm:min-h-0 px-2 py-0.5 rounded bg-[#18181B] text-white pressable text-[11px]" :disabled="deletingGoalId === goal.id" @click="removeGoal(goal)">{{ deletingGoalId === goal.id ? $t('tasks.0249') : $t('agents.0269') }}</button>
                <button class="min-h-[40px] sm:min-h-0 px-2 py-0.5 rounded border border-[#EAEAEF] bg-white pressable text-[11px]" @click="confirmGoalId = null">{{ $t('agents.0048') }}</button>
              </template>
              <template v-else>
                <button class="min-h-[40px] sm:min-h-0 px-2 py-0.5 rounded border border-[#EAEAEF] bg-white pressable text-[#52525B] hover:text-[#111113] hover:border-[#C7C7D1] inline-flex items-center gap-1 text-[11px]" @click="suggestGoal = { id: goal.id, title: goal.title }"><Target class="w-3 h-3" />{{ $t('tasks.0250') }}</button>
                <button class="min-h-[40px] sm:min-h-0 px-2 py-0.5 rounded border border-[#EAEAEF] bg-white pressable text-[#52525B] hover:text-[#B42318] hover:border-[#FECDCA] inline-flex items-center gap-1 text-[11px]" @click="removeGoal(goal)"><Trash2 class="w-3 h-3" />{{ $t('agents.0270') }}</button>
              </template>
            </div>
          </div>
        </div>
      </section>

      <section v-if="suggestGoal && selectedAgentId" class="rounded-xl border border-[#EAEAEF] bg-white card-shadow overflow-hidden">
        <GoalSuggestionsPane :agent-id="selectedAgentId" :goal-id="suggestGoal.id" :goal-title="suggestGoal.title" @updated="loadAll" @toast="emit('toast', $event)" />
      </section>

      <section class="rounded-xl border border-[#EAEAEF] bg-white card-shadow overflow-hidden">
        <div class="px-3 py-2 flex items-center justify-between border-b border-[#EAEAEF]">
          <span class="inline-flex items-center gap-1.5 font-semibold text-[#111113]"><Activity class="w-3.5 h-3.5 text-[#111113]" />{{ $t('tasks.0251') }}</span>
          <button v-if="channelId && selectedAgentId" class="min-h-[40px] sm:min-h-0 inline-flex items-center gap-1 text-[11px] text-[#52525B] hover:text-[#111113] hover:underline disabled:opacity-50" :disabled="resetting" @click="resetSideChat">
            <RotateCcw class="w-3 h-3" :class="{ 'animate-spin': resetting }" />{{ $t('tasks.0252') }}</button>
        </div>
        <div class="px-3 py-2 border-b border-[#EAEAEF] flex items-center gap-1.5 flex-wrap">
          <span class="inline-flex items-center gap-1 text-[11px] text-[#52525B]"><Users class="w-3 h-3" />{{ $t('tasks.0253') }}{{ subagents.length }}</span>
          <span v-if="!subagents.length" class="text-[10px] text-[#8A8A93]">{{ $t('tasks.0254') }}</span>
          <span v-for="sub in subagents" :key="sub.id" class="px-1.5 py-0.5 rounded text-[10px] inline-flex items-center gap-1" :class="statusClass(sub.status)">
            {{ sub.name }}<span class="opacity-70">{{ sub.status }}</span>
          </span>
        </div>
        <div v-if="loading" class="px-3 py-5 text-center text-[#8A8A93]"><Loader2 class="w-3.5 h-3.5 inline animate-spin mr-1" />{{ $t('tasks.0255') }}</div>
        <div v-else-if="!activity.length" class="px-3 py-5 text-center text-[#8A8A93]">{{ $t('tasks.0256') }}</div>
        <div v-else class="px-3 py-2 space-y-2">
          <div v-for="item in activity" :key="item.id" class="relative pl-3 border-l-2 border-[#EAEAEF]">
            <div class="flex items-start justify-between gap-2">
              <span class="font-medium text-[#111113] leading-snug break-words">{{ item.title }}</span>
              <span class="px-1.5 py-0.5 rounded text-[10px] shrink-0" :class="statusClass(item.status)">{{ statusLabel(item.status) }}</span>
            </div>
            <p v-if="item.summary" class="text-[11px] text-[#52525B] break-words">{{ item.summary }}</p>
            <div class="text-[10px] text-[#8A8A93]">{{ formatTime(item.timestamp) }}<template v-if="item.goal_id">{{ $t('tasks.0257') }}{{ item.goal_id }}</template></div>
          </div>
        </div>
      </section>
    </template>
  </div>
</template>
