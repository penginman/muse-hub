<script setup lang="ts">import { t as i18nText } from '@/i18n'

import { computed, ref, watch } from 'vue'
import { ArrowUpRight, GitBranch, Loader2, Monitor, ShieldCheck } from 'lucide-vue-next'
import FeishuCard from '@/components/shared/FeishuCard.vue'
import SoulProposalList from '@/components/tasks/SoulProposalList.vue'
import ApprovalEditModal from '@/components/tasks/ApprovalEditModal.vue'
import { interactionApi } from '@/api/interactions'
import { useClientPager } from '@/composables/useClientPager'
import type { AgentOut, ChannelOut, InteractionOut } from '@/types/muse'
import './polishDarkGuards.css'

type RespondPayload = { id: number; action: 'approve' | 'reject' | 'continue' | 'decide'; choice_id?: string; note?: string; pin?: string }

const props = defineProps<{ interactions: InteractionOut[]; channels: ChannelOut[]; agents: AgentOut[] }>()
const emit = defineEmits<{
  (e: 'respond', payload: RespondPayload): void
  (e: 'openCloud', payload: { agentId: number; url: string }): void
  (e: 'jumpChannel', channelId: number): void
  (e: 'openVm', agent: AgentOut): void
  (e: 'refresh'): void
  (e: 'toast', payload: { text: string; tone: 'info' | 'success' | 'error' }): void
}>()

type QueueView = 'pending' | 'history'
type HistoryFilter = 'all' | 'approved' | 'rejected' | 'expired'
type KindFilter = 'all' | 'muse_native_approval' | 'external_action' | 'approval'
type EditTarget = { agentId: number; approvalId: string; title: string; interactionId: number }
const historyOptions: Array<{ key: HistoryFilter; label: string }> = [
  { key: 'all', label: i18nText("agents.0104") },
  { key: 'approved', label: i18nText("tasks.0069") },
  { key: 'rejected', label: i18nText("tasks.0070") },
  { key: 'expired', label: i18nText("common.0014") },
]
const kindOptions: Array<{ key: KindFilter; label: string }> = [
  { key: 'all', label: i18nText("tasks.0405") },
  { key: 'muse_native_approval', label: i18nText("tasks.0073") },
  { key: 'external_action', label: i18nText("tasks.0072") },
  { key: 'approval', label: i18nText("tasks.0071") },
]
const editTarget = ref<EditTarget | null>(null)
const localNote = ref<Record<number, string>>({})
const view = ref<QueueView>('pending')
const historyFilter = ref<HistoryFilter>('all')
const channelFilter = ref<number>(0)
const kindFilter = ref<KindFilter>('all')
const centerTab = ref<'interactions' | 'soul'>('interactions')
const busyId = ref<number | null>(null)
const rowError = ref<Record<number, string>>({})
const kindLabels: Record<InteractionOut['kind'], string> = {
  approval: i18nText("tasks.0071"),
  external_action: i18nText("tasks.0072"),
  muse_native_approval: i18nText("tasks.0073"),
}

const scoped = computed(() => props.interactions.filter((i) => !channelFilter.value || i.channel_id === channelFilter.value))
const kindScoped = computed(() => kindFilter.value === 'all' ? scoped.value : scoped.value.filter((i) => i.kind === kindFilter.value))
const pendingCount = computed(() => scoped.value.filter((i) => i.status === 'pending').length)
const historyCount = computed(() => scoped.value.filter((i) => i.status !== 'pending').length)
const filtered = computed(() => {
  if (view.value === 'pending') return kindScoped.value.filter((i) => i.status === 'pending')
  const history = kindScoped.value.filter((i) => i.status !== 'pending')
  if (historyFilter.value === 'all') return history
  if (historyFilter.value === 'approved') return history.filter((i) => i.status === 'approved' || i.status === 'continued')
  if (historyFilter.value === 'rejected') return history.filter((i) => i.status === 'rejected')
  return history.filter((i) => i.status === 'expired')
})
const pager = useClientPager(filtered, 20)
watch([view, historyFilter, channelFilter, kindFilter], () => pager.reset())

function channelName(id: number): string {
  return props.channels.find((c) => c.id === id)?.name || i18nText("tasks.0041", { 0: id })
}
function agentName(item: InteractionOut): string {
  return props.agents.find((a) => a.id === item.agent_id)?.display_name || `Agent #${item.agent_id}`
}
function directAgentForChannel(channelId: number): AgentOut | null {
  const memberIds = new Set(props.channels.find((c) => c.id === channelId)?.members.map((m) => m.agent_id) || [])
  return props.agents.find((a) => memberIds.has(a.id) && a.transport === 'muse_direct') || null
}
function directAgentForItem(item: InteractionOut): AgentOut | null {
  const triggerAgent = props.agents.find((a) => a.id === item.agent_id && a.transport === 'muse_direct')
  return triggerAgent || directAgentForChannel(item.channel_id)
}
function waitedMinutes(item: InteractionOut): number {
  const diff = Date.now() - new Date(item.created_at).getTime()
  return Math.max(0, Math.floor(diff / 60000))
}
function shortTime(iso: string): string {
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  const p = (n: number) => String(n).padStart(2, '0')
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}
function statusText(status: InteractionOut['status']): string {
  const map: Record<InteractionOut['status'], string> = { pending: i18nText("tasks.0074"), approved: i18nText("tasks.0069"), rejected: i18nText("tasks.0070"), continued: i18nText("tasks.0075"), expired: i18nText("common.0014") }
  return map[status] || status
}
async function respondNow(item: InteractionOut, payload: RespondPayload): Promise<void> {
  if (busyId.value !== null) return
  busyId.value = item.id
  if (rowError.value[item.id]) rowError.value = { ...rowError.value, [item.id]: '' }
  try {
    await interactionApi.respond(payload.id, payload)
    localNote.value = { ...localNote.value, [item.id]: i18nText("tasks.0076") }
    emit('toast', { text: i18nText("tasks.0077"), tone: 'success' })
    emit('refresh')
  } catch (reason) {
    const text = reason instanceof Error && reason.message ? reason.message : i18nText("tasks.0078")
    rowError.value = { ...rowError.value, [item.id]: text }
    emit('toast', { text: i18nText("tasks.0079", { 0: text }), tone: 'error' })
  } finally {
    if (busyId.value === item.id) busyId.value = null
  }
}
function onApprovalSaved(result: { approved: boolean; saved: boolean; agentId: number; approvalId: string }): void {
  if (result.saved) {
    const match = props.interactions.find(
      (item) => item.agent_id === result.agentId && item.external_approval_id === result.approvalId,
    )
    if (match) localNote.value = { ...localNote.value, [match.id]: result.approved ? i18nText("tasks.0080") : i18nText("tasks.0081") }
  }
  editTarget.value = null
  emit('refresh')
}
</script>

<template>
  <main class="flex-1 min-w-0 flex flex-col bg-[#F7F7F8] overflow-hidden">
    <header class="h-14 shrink-0 px-3.5 sm:px-6 bg-white border-b border-[#EAEAEF] flex items-center justify-between gap-3">
      <div class="flex items-center gap-2 min-w-0">
        <ShieldCheck class="w-4 h-4 text-[#52525B] shrink-0" />
        <h1 class="text-[15px] font-semibold text-[#111113] whitespace-nowrap">{{ $t('tasks.0082') }}</h1>
        <span class="hidden lg:block text-[11px] text-[#8A8A93] truncate">{{ $t('tasks.0083') }}</span>
      </div>
      <select v-model.number="channelFilter" :aria-label="$t('common.6589')" class="h-10 sm:h-9 max-w-[150px] px-2.5 rounded-lg border border-[#EAEAEF] bg-white text-[16px] sm:text-xs text-[#52525B] outline-none focus:border-[#C7C7D1]">
        <option :value="0">{{ $t('tasks.0084') }}</option>
        <option v-for="c in channels" :key="c.id" :value="c.id">{{ c.name }}</option>
      </select>
    </header>

    <div class="shrink-0 bg-white border-b border-[#EAEAEF]">
      <div class="max-w-[1200px] mx-auto px-3.5 sm:px-6 flex items-center gap-1 overflow-x-auto no-scrollbar">
        <button type="button" class="h-10 sm:h-9 px-3 inline-flex items-center gap-1 text-xs font-medium whitespace-nowrap border-b-2 transition-colors" :class="centerTab === 'interactions' ? 'border-[#18181B] text-[#111113]' : 'border-transparent text-[#8A8A93] hover:text-[#111113]'" @click="centerTab = 'interactions'"><ShieldCheck class="w-3.5 h-3.5" />{{ $t('tasks.0073') }}</button>
        <button type="button" class="h-10 sm:h-9 px-3 inline-flex items-center gap-1 text-xs font-medium whitespace-nowrap border-b-2 transition-colors" :class="centerTab === 'soul' ? 'border-[#18181B] text-[#111113]' : 'border-transparent text-[#8A8A93] hover:text-[#111113]'" @click="centerTab = 'soul'"><GitBranch class="w-3.5 h-3.5" />{{ $t('tasks.0085') }}</button>
      </div>
    </div>

    <div class="flex-1 overflow-y-auto feishu-scroll">
      <div class="max-w-[1200px] mx-auto px-3.5 sm:px-6 py-4 sm:py-5">
        <SoulProposalList v-if="centerTab === 'soul'" @toast="emit('toast', $event)" />
        <template v-else>
          <div class="mb-3 flex flex-wrap items-center gap-2">
            <div class="flex items-center gap-0.5 p-1 rounded-xl bg-[#F4F4F5] text-xs" role="tablist" :aria-label="$t('common.6703')">
              <button role="tab" :aria-selected="view === 'pending'" class="h-8 px-2.5 rounded-lg inline-flex items-center gap-1 whitespace-nowrap transition-colors" :class="view === 'pending' ? 'bg-white text-[#111113] font-medium shadow-[0_1px_2px_rgba(15,23,42,0.08)]' : 'text-[#52525B] hover:text-[#111113]'" @click="view = 'pending'">
                <span>{{ $t('tasks.0086') }}</span><span class="text-[10px] tabular-nums text-[#8A8A93]">{{ pendingCount }}</span>
              </button>
              <button role="tab" :aria-selected="view === 'history'" class="h-8 px-2.5 rounded-lg inline-flex items-center gap-1 whitespace-nowrap transition-colors" :class="view === 'history' ? 'bg-white text-[#111113] font-medium shadow-[0_1px_2px_rgba(15,23,42,0.08)]' : 'text-[#52525B] hover:text-[#111113]'" @click="view = 'history'">
                <span>{{ $t('tasks.0087') }}</span><span class="text-[10px] tabular-nums text-[#8A8A93]">{{ historyCount }}</span>
              </button>
            </div>
            <select v-model="kindFilter" :aria-label="$t('tasks.0406')" class="h-8 px-2 rounded-lg border border-[#EAEAEF] bg-white text-[16px] sm:text-xs text-[#52525B] outline-none focus:border-[#C7C7D1]">
              <option v-for="opt in kindOptions" :key="opt.key" :value="opt.key">{{ opt.label }}</option>
            </select>
            <div v-if="view === 'history'" class="flex items-center gap-1 overflow-x-auto no-scrollbar" role="group" :aria-label="$t('common.6818')">
              <button v-for="opt in historyOptions" :key="opt.key" type="button" class="h-8 px-2.5 rounded-lg border whitespace-nowrap text-[11px]" :class="historyFilter === opt.key ? 'border-[#18181B] text-[#111113] bg-white' : 'border-transparent text-[#8A8A93] hover:text-[#111113]'" @click="historyFilter = opt.key">{{ opt.label }}</button>
            </div>
            <span class="ml-auto text-[11px] text-[#8A8A93] tabular-nums">{{ filtered.length }}{{ $t('agents.0428') }}</span>
          </div>

          <div v-if="filtered.length === 0" class="mx-auto mt-10 max-w-md rounded-2xl bg-white border border-[#EAEAEF] p-8 text-center space-y-1.5">
            <p class="text-sm font-semibold text-[#111113]">{{ view === 'pending' ? $t('tasks.0088') : $t('tasks.0089') }}</p>
            <p class="text-xs text-[#8A8A93]">{{ $t('tasks.0090') }}</p>
          </div>

          <div v-else class="grid grid-cols-1 lg:grid-cols-2 gap-4">
            <div v-for="item in pager.items.value" :key="item.id" class="min-w-0">
              <div class="mb-1.5 flex flex-wrap items-center justify-between gap-1 px-1">
                <p class="min-w-0 flex flex-wrap items-center gap-x-1.5 gap-y-0.5 text-[11px] text-[#8A8A93]">
                  <span class="font-medium text-[#52525B]">{{ $t('tasks.0091') }}{{ agentName(item) }}</span>
                  <span aria-hidden="true">·</span><span>{{ kindLabels[item.kind] || item.kind }}</span>
                  <span aria-hidden="true">·</span><span class="truncate max-w-[200px]">{{ $t('tasks.0092') }}{{ item.title || $t('tasks.0093') }}</span>
                  <span aria-hidden="true">·</span><span class="tabular-nums">{{ shortTime(item.created_at) }}</span>
                  <span v-if="item.status === 'pending'" class="tabular-nums">{{ $t('tasks.0094') }}{{ waitedMinutes(item) }}{{ $t('tasks.0095') }}</span>
                  <span v-else class="rounded-md px-1.5 py-0.5 bg-[#F4F4F5] text-[#52525B]">{{ statusText(item.status) }}</span>
                  <span v-if="localNote[item.id]" class="rounded-md px-1.5 py-0.5 bg-[#F4F4F5] text-[#52525B]">{{ localNote[item.id] }}</span>
                </p>
                <div class="flex items-center gap-0.5 shrink-0">
                  <button v-if="item.status === 'pending' && directAgentForItem(item)" type="button" class="min-h-[40px] inline-flex items-center gap-0.5 px-2 rounded-lg text-[11px] text-[#52525B] hover:bg-[#F4F4F5]" @click="emit('openVm', directAgentForItem(item)!)"><Monitor class="w-3.5 h-3.5" />{{ $t('agents.0070') }}</button>
                  <button v-if="item.status === 'pending' && item.kind === 'muse_native_approval' && item.external_approval_id" type="button" class="min-h-[40px] inline-flex items-center gap-0.5 px-2 rounded-lg text-[11px] text-[#52525B] hover:bg-[#F4F4F5]" @click="editTarget = { agentId: item.agent_id, approvalId: item.external_approval_id as string, title: item.title, interactionId: item.id }"><ShieldCheck class="w-3.5 h-3.5" />{{ $t('tasks.0096') }}</button>
                  <button type="button" class="min-h-[40px] inline-flex items-center gap-0.5 px-2 rounded-lg text-[11px] text-[#52525B] hover:bg-[#F4F4F5]" @click="emit('jumpChannel', item.channel_id)">{{ $t('tasks.0097') }}<ArrowUpRight class="w-3.5 h-3.5" /></button>
                </div>
              </div>
              <div class="relative">
                <FeishuCard :interaction="item" :class="busyId === item.id ? 'pointer-events-none opacity-50' : ''" @respond="respondNow(item, $event)" @open-cloud="emit('openCloud', $event)" />
                <div v-if="busyId === item.id" class="absolute inset-0 z-10 flex items-center justify-center gap-1.5 rounded-2xl bg-white/80">
                  <Loader2 class="w-4 h-4 animate-spin text-[#52525B]" /><span class="text-xs text-[#52525B]">{{ $t('tasks.0098') }}</span>
                </div>
              </div>
              <p v-if="rowError[item.id]" role="alert" class="mt-1 px-1 text-[11px] text-red-600 dark:text-red-400">{{ $t('tasks.0099') }}{{ rowError[item.id] }}</p>
              <p v-if="!rowError[item.id] && item.status === 'pending'" class="mt-1 px-1 text-[10px] text-[#8A8A93]">{{ $t('tasks.0100') }}{{ channelName(item.channel_id) }}{{ $t('tasks.0101') }}</p>
            </div>
          </div>

          <div v-if="pager.pages.value > 1" class="mt-4 flex items-center justify-between text-[11px] text-[#8A8A93]">
            <button type="button" class="h-10 px-3 rounded-lg border border-[#EAEAEF] bg-white text-[#52525B] hover:bg-[#F4F4F5] disabled:opacity-40" :disabled="pager.page.value <= 1" @click="pager.prev()">{{ $t('agents.0505') }}</button>
            <span class="tabular-nums">{{ pager.page.value }} / {{ pager.pages.value }}{{ $t('agents.0506') }}{{ filtered.length }}{{ $t('tasks.0102') }}</span>
            <button type="button" class="h-10 px-3 rounded-lg border border-[#EAEAEF] bg-white text-[#52525B] hover:bg-[#F4F4F5] disabled:opacity-40" :disabled="pager.page.value >= pager.pages.value" @click="pager.next()">{{ $t('agents.0508') }}</button>
          </div>
        </template>
      </div>
    </div>
  </main>
  <ApprovalEditModal
    :open="!!editTarget"
    :agent-id="editTarget?.agentId ?? 0"
    :approval-id="editTarget?.approvalId ?? ''"
    @close="editTarget = null"
    @saved="onApprovalSaved"
    @toast="emit('toast', $event)"
  />
</template>
