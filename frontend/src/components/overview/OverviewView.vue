<script setup lang="ts">import { t as i18nText } from '@/i18n'

import { computed, onMounted, ref } from 'vue'
import { Activity, Bot, Clock, Gauge, Image, ListChecks, Mail, MessageSquare, Monitor, Plus, Radar, RefreshCw, Search, ShieldCheck } from 'lucide-vue-next'
import { agentApi } from '@/api/agents'
import { overviewApi } from '@/api/overview'
import { ApiError } from '@/api/client'
import AgentQuotaCenter from '@/components/agents/AgentQuotaCenter.vue'
import FleetEmailInboxModal from '@/components/agents/FleetEmailInboxModal.vue'
import FleetGalleryModal from '@/components/agents/FleetGalleryModal.vue'
import FleetMemoryModal from '@/components/agents/FleetMemoryModal.vue'
import OverviewAlertsBanner from './OverviewAlertsBanner.vue'
import IdeaCardsStrip from './IdeaCardsStrip.vue'
import VmPreviewWall from './VmPreviewWall.vue'
import AgentApiAccessPanel from '@/components/channels/AgentApiAccessPanel.vue'
import GlobalRulesEditor from './GlobalRulesEditor.vue'
import type { VmPreviewItem } from '@/api/vmMediaOps'
import type { AgentOut, ChannelOut, OverviewAlertOut, OverviewOut } from '@/types/muse'

const props = defineProps<{ agents: AgentOut[]; channels: ChannelOut[] }>()
const emit = defineEmits<{
  (e: 'toast', payload: { text: string; tone: 'info' | 'success' | 'error' }): void
  (e: 'openChat', channelId: number): void
  (e: 'openDm', agentId: number): void
  (e: 'openVm', agent: AgentOut): void
  (e: 'openCloudLogin', agent: AgentOut): void
  (e: 'openChannelTask', channelId: number): void
  (e: 'openApprovals'): void
  (e: 'openAddAgent'): void
  (e: 'refreshed'): void
}>()

const data = ref<OverviewOut | null>(null)
const loading = ref(false)
const inspecting = ref(false)
const mobileTab = ref<'fleet' | 'tasks' | 'jobs' | 'api' | 'rules'>('fleet')
const quotaOpen = ref(false)
const quotaAgentId = ref<number | null>(null)
const memoryOpen = ref(false)
const galleryOpen = ref(false)
const emailOpen = ref(false)
const failoverBusy = ref<number | null>(null)
function openQuotaCenter() { quotaAgentId.value = null; quotaOpen.value = true }
defineExpose({ openQuotaCenter })
function onPreviewTakeover(item: VmPreviewItem) {
  const agent = props.agents.find((a) => a.id === item.agent_id)
  if (agent) emit('openVm', agent)
  else emit('toast', { text: i18nText("tasks.0020"), tone: 'error' })
}

const kpis = computed(() => {
  const d = data.value
  if (!d) return []
  return [
    { label: i18nText("tasks.0021"), value: `${d.agents_summary.online}/${d.agents_summary.total}`, sub: i18nText("tasks.0022", { 0: d.agents_summary.working }), icon: Bot },
    { label: i18nText("tasks.0023"), value: d.quota_summary.average_remaining_percent == null ? '—' : `${d.quota_summary.average_remaining_percent}%`, sub: i18nText("tasks.0024", { 0: d.quota_summary.checked_count, "1": d.quota_summary.total_topup_balance }), icon: Gauge },
    { label: i18nText("tasks.0025"), value: d.tasks_summary.pending + d.tasks_summary.running + d.tasks_summary.waiting_human + (d.tasks_summary.rejected || 0), sub: i18nText("tasks.0026", { 0: d.tasks_summary.pending, "1": d.tasks_summary.running }), icon: ListChecks },
    { label: i18nText("tasks.0027"), value: d.pending_approvals_count, sub: i18nText("tasks.0028"), icon: ShieldCheck },
  ]
})

const activeTaskCount = computed(() => {
  const t = data.value?.tasks_summary
  return t ? t.pending + t.running + t.waiting_human + (t.rejected || 0) : 0
})

async function load() {
  loading.value = true
  try { data.value = await overviewApi.get() }
  catch (err) { emit('toast', { text: err instanceof ApiError ? err.message : i18nText("tasks.0029"), tone: 'error' }) }
  finally { loading.value = false }
}

async function inspect() {
  inspecting.value = true
  try {
    const res = await agentApi.healthCheck(true)
    await load()
    emit('refreshed')
    const bad = res.results.filter((r) => !r.ok).length
    emit('toast', { text: bad ? i18nText("tasks.0030", { 0: res.checked, "1": bad }) : i18nText("tasks.0031", { 0: res.checked }), tone: bad ? 'error' : 'success' })
  } catch (err) {
    emit('toast', { text: err instanceof ApiError ? err.message : i18nText("tasks.0032"), tone: 'error' })
  } finally { inspecting.value = false }
}

function handleAlert(kind: string, alert: OverviewAlertOut) {
  if (kind === 'low_quota') { quotaAgentId.value = alert.agent_id ?? null; quotaOpen.value = true; return }
  if (kind === 'job_error') { if (alert.channel_id) emit('openChat', alert.channel_id); return }
  const agent = props.agents.find((a) => a.id === alert.agent_id)
  if (!agent) return
  if (kind === 'auth_expired') emit('openCloudLogin', agent)
  if (kind === 'stalled') emit('openVm', agent)
}

async function handleFailover(alert: OverviewAlertOut) {
  if (failoverBusy.value !== null) return
  if (!alert.agent_id) {
    emit('toast', { text: i18nText("tasks.0033"), tone: 'error' })
    return
  }
  failoverBusy.value = alert.agent_id
  try {
    const res = await agentApi.failoverTasks(alert.agent_id)
    await load()
    emit('refreshed')
    const text = res.reassigned_count
      ? i18nText("tasks.0034", { 0: res.reassigned_count, "1": res.skipped_count ? i18nText("tasks.0395", { 0: res.skipped_count }) : '' })
      : res.skipped_count
        ? i18nText("tasks.0035", { 0: res.skipped_count })
        : i18nText("tasks.0036")
    emit('toast', { text, tone: res.reassigned_count ? 'success' : 'info' })
  } catch (err) {
    emit('toast', { text: err instanceof ApiError ? err.message : i18nText("tasks.0037"), tone: 'error' })
  } finally { failoverBusy.value = null }
}

function statusLabel(a: AgentOut): string {
  const map: Record<string, string> = { idle: i18nText("agents.0785"), thinking: i18nText("tasks.0038"), working: i18nText("tasks.0039"), discussing: i18nText("tasks.0040"), waiting_human: i18nText("agents.0054"), auth_expired: i18nText("layout.0042"), offline: i18nText("agents.0056"), pending_handshake: i18nText("agents.0055") }
  return map[a.status] || a.status
}
function statusTone(a: AgentOut): string {
  if (a.status === 'auth_expired' || a.status === 'offline') return 'bg-[#EF4444]'
  if (a.status === 'working' || a.status === 'thinking' || a.status === 'discussing') return 'bg-[#2563EB]'
  if (a.status === 'waiting_human') return 'bg-[#F59E0B]'
  return 'bg-[#10B981]'
}
function remaining(a: AgentOut): number | null {
  return a.quota_percent_used == null ? null : Math.max(0, Math.min(100, Math.round(100 - a.quota_percent_used)))
}
function channelName(id: number): string {
  return props.channels.find((c) => c.id === id)?.name || i18nText("tasks.0041", { 0: id })
}
function agentHandle(id: number | null, handle: string | null): string {
  return handle ? '@' + handle : id ? '@' + id : i18nText("tasks.0042")
}
function timeAgo(iso: string): string {
  const diff = Date.now() - new Date(iso).getTime()
  if (diff < 60000) return i18nText("settings.0067")
  if (diff < 3600000) return Math.floor(diff / 60000) + i18nText("tasks.0043")
  if (diff < 86400000) return Math.floor(diff / 3600000) + i18nText("tasks.0044")
  return Math.floor(diff / 86400000) + i18nText("tasks.0045")
}
function nextRun(iso: string | null): string {
  if (!iso) return i18nText("tasks.0046")
  return new Date(iso).toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false })
}
onMounted(load)
</script>

<template>
  <main class="flex-1 min-w-0 flex flex-col bg-[#F7F7F8] overflow-hidden">
    <header class="h-[56px] px-3.5 sm:px-6 bg-white/90 backdrop-blur-md border-b border-[#ECECEF] flex items-center justify-between gap-2 shrink-0">
      <div class="min-w-0">
        <h1 class="text-[15px] font-semibold text-[#111113] tracking-[-0.01em] flex items-center gap-2 truncate"><Radar class="w-4 h-4 text-[#52525B] shrink-0" />{{ $t('tasks.0047') }}</h1>
      </div>
      <div class="flex items-center gap-1.5 shrink-0">
        <button :title="$t('common.4153')" class="w-8 h-8 rounded-xl border border-[#E4E4E8] bg-white text-[#6E6E77] hover:text-[#111113] hover:border-[#C7C7D1] pressable flex items-center justify-center shrink-0" :disabled="loading" @click="load" :aria-label="$t('common.4153')"><RefreshCw class="w-3.5 h-3.5" :class="{ 'animate-spin': loading }" /></button>
        <button class="h-8 px-2.5 rounded-xl bg-[#F4F4F5] hover:bg-[#EAEAEF] text-[#111113] text-xs font-medium pressable inline-flex items-center gap-1.5 whitespace-nowrap shrink-0" :disabled="inspecting" @click="inspect"><Activity class="w-3.5 h-3.5 text-[#52525B]" /><span class="sm:hidden">{{ $t('tasks.0048') }}</span><span class="hidden sm:inline">{{ inspecting ? $t('agents.0109') : $t('agents.0110') }}</span></button>
        <button class="h-8 px-3 rounded-xl bg-[#18181B] hover:bg-[#27272A] text-white text-xs font-medium pressable inline-flex items-center gap-1 whitespace-nowrap shrink-0" @click="emit('openAddAgent')"><Plus class="w-3.5 h-3.5" /><span class="sm:hidden">{{ $t('agents.0121') }}</span><span class="hidden sm:inline">{{ $t('chat.0216') }}</span></button>
      </div>
    </header>

    <div class="flex-1 overflow-y-auto feishu-scroll px-3.5 py-4 sm:px-6 sm:py-5">
      <div class="max-w-[1080px] mx-auto space-y-4">
        <div v-if="!data && loading" class="py-16 text-center text-xs text-[#8A8A93]">{{ $t('tasks.0049') }}</div>
        <template v-else-if="data">
          <div class="flex items-center gap-2 overflow-x-auto no-scrollbar">
            <button class="h-8 px-3 rounded-xl border border-[#EAEAEF] bg-white hover:border-[#C7C7D1] text-[#111113] text-xs font-medium pressable inline-flex items-center gap-1.5 whitespace-nowrap shrink-0" @click="memoryOpen = true"><Search class="w-3.5 h-3.5 text-[#6E6E77]" />{{ $t('agents.0115') }}</button>
            <button class="h-8 px-3 rounded-xl border border-[#EAEAEF] bg-white hover:border-[#C7C7D1] text-[#111113] text-xs font-medium pressable inline-flex items-center gap-1.5 whitespace-nowrap shrink-0" @click="galleryOpen = true"><Image class="w-3.5 h-3.5 text-[#6E6E77]" />{{ $t('layout.0031') }}</button>
            <button class="h-8 px-3 rounded-xl border border-[#EAEAEF] bg-white hover:border-[#C7C7D1] text-[#111113] text-xs font-medium pressable inline-flex items-center gap-1.5 whitespace-nowrap shrink-0" @click="emailOpen = true"><Mail class="w-3.5 h-3.5 text-[#6E6E77]" />{{ $t('agents.0117') }}</button>
          </div>

          <OverviewAlertsBanner :alerts="data.alerts" @action="handleAlert($event.kind, $event.alert)" @failover="handleFailover" />

          <div class="grid grid-cols-2 lg:grid-cols-4 gap-3">
            <button v-for="k in kpis" :key="k.label" class="text-left p-4 rounded-2xl bg-white border border-[#EAEAEF] pressable hover:border-[#D0D0D8] hover:shadow-[0_4px_16px_rgba(0,0,0,0.04)] transition-[border-color,box-shadow]" @click="k.label === $t('tasks.0027') ? emit('openApprovals') : k.label === $t('tasks.0023') ? openQuotaCenter() : load()">
              <div class="flex items-center justify-between gap-2">
                <span class="text-[12px] font-medium text-[#6E6E77] truncate">{{ k.label }}</span>
                <component :is="k.icon" class="w-4 h-4 text-[#A1A1AA] shrink-0" />
              </div>
              <div class="mt-2 text-[24px] sm:text-[26px] font-semibold tracking-tight tabular-nums text-[#111113] leading-8">{{ k.value }}</div>
              <div class="mt-1 text-[11px] text-[#8A8A93] truncate">{{ k.sub }}</div>
            </button>
          </div>

          <VmPreviewWall :agents="agents" @takeover="onPreviewTakeover" />

          <div class="lg:hidden flex items-center gap-1 p-1 rounded-xl bg-[#ECECEF] text-xs">
            <button class="flex-1 min-h-[34px] rounded-lg pressable" :class="mobileTab === 'fleet' ? 'bg-white text-[#111113] font-medium shadow-[0_1px_2px_rgba(0,0,0,0.06)]' : 'text-[#6E6E77]'" @click="mobileTab = 'fleet'">{{ $t('tasks.0050') }}</button>
            <button class="flex-1 min-h-[34px] rounded-lg pressable" :class="mobileTab === 'tasks' ? 'bg-white text-[#111113] font-medium shadow-[0_1px_2px_rgba(0,0,0,0.06)]' : 'text-[#6E6E77]'" @click="mobileTab = 'tasks'">{{ $t('tasks.0025') }}</button>
            <button class="flex-1 min-h-[34px] rounded-lg pressable" :class="mobileTab === 'jobs' ? 'bg-white text-[#111113] font-medium shadow-[0_1px_2px_rgba(0,0,0,0.06)]' : 'text-[#6E6E77]'" @click="mobileTab = 'jobs'">{{ $t('tasks.0051') }}</button>
            <button data-testid="overview-mobile-tab-api" class="flex-1 min-h-[34px] rounded-lg pressable truncate px-1" :class="mobileTab === 'api' ? 'bg-white text-[#111113] font-medium shadow-[0_1px_2px_rgba(0,0,0,0.06)]' : 'text-[#6E6E77]'" @click="mobileTab = 'api'">{{ $t('layout.0123') }}</button>
            <button data-testid="overview-mobile-tab-rules" class="flex-1 min-h-[34px] rounded-lg pressable truncate px-1" :class="mobileTab === 'rules' ? 'bg-white text-[#111113] font-medium shadow-[0_1px_2px_rgba(0,0,0,0.06)]' : 'text-[#6E6E77]'" @click="mobileTab = 'rules'">{{ $t('layout.0147') }}</button>
          </div>

          <div class="lg:grid lg:grid-cols-[1.15fr_1fr] lg:gap-4 space-y-4 lg:space-y-0 items-start">
            <section class="rounded-2xl bg-white border border-[#EAEAEF] overflow-hidden" :class="mobileTab === 'fleet' ? '' : 'hidden lg:block'">
              <div class="px-4 py-3 border-b border-[#F1F1F3] flex items-center justify-between"><span class="text-[13px] font-semibold text-[#111113]">{{ $t('tasks.0050') }}</span><span class="text-[11px] text-[#8A8A93] tabular-nums">{{ data.agents_summary.online }}{{ $t('tasks.0052') }}{{ data.agents_summary.low_quota }}{{ $t('tasks.0053') }}</span></div>
              <div v-if="!agents.length" class="py-10 text-center text-xs text-[#8A8A93]">{{ $t('tasks.0054') }}</div>
              <div v-else class="divide-y divide-[#F1F1F3] max-h-[420px] overflow-y-auto feishu-scroll">
                <div v-for="a in agents" :key="a.id" class="px-4 py-3 flex items-center gap-3 hover:bg-[#FAFAFB] transition-colors">
                  <div class="relative w-9 h-9 rounded-xl bg-[#ECEEF2] text-[#27272A] text-xs font-semibold flex items-center justify-center shrink-0 ring-1 ring-black/[0.05]">{{ a.handle.slice(0, 2).toUpperCase() }}<span class="absolute -bottom-0.5 -right-0.5 w-2.5 h-2.5 rounded-full ring-2 ring-white" :class="statusTone(a)" /></div>
                  <div class="min-w-0 flex-1">
                    <div class="flex items-center gap-2"><span class="text-[13px] font-medium text-[#111113] truncate">{{ a.display_name }}</span><span class="text-[11px] text-[#8A8A93] shrink-0">{{ statusLabel(a) }}</span></div>
                    <div class="text-[11px] text-[#8A8A93] truncate mt-0.5">{{ a.current_step || (a.status === 'idle' ? $t('agents.0057') : $t('tasks.0055')) }}</div>
                    <div class="mt-1.5 flex items-center gap-2"><div class="h-1 rounded-full bg-[#ECECEF] flex-1 overflow-hidden"><div class="h-full rounded-full transition-all" :class="(remaining(a) ?? 100) < 20 ? 'bg-[#EF4444]' : 'bg-[#18181B]'" :style="{ width: (remaining(a) ?? 0) + '%' }" /></div><span class="text-[10px] font-mono tabular-nums text-[#6E6E77] shrink-0">{{ remaining(a) == null ? '—' : remaining(a) + '%' }}</span></div>
                  </div>
                  <div class="flex items-center gap-1 shrink-0">
                    <button :title="$t('agents.0068')" class="w-8 h-8 rounded-xl bg-[#F4F4F5] hover:bg-[#EAEAEF] text-[#52525B] hover:text-[#111113] pressable flex items-center justify-center" @click="emit('openDm', a.id)" :aria-label="$t('agents.0068')"><MessageSquare class="w-3.5 h-3.5" /></button>
                    <button v-if="a.transport === 'muse_direct'" :title="$t('chat.0185')" class="w-8 h-8 rounded-xl bg-[#F4F4F5] hover:bg-[#EAEAEF] text-[#52525B] hover:text-[#111113] pressable flex items-center justify-center" @click="emit('openVm', a)" :aria-label="$t('chat.0185')"><Monitor class="w-3.5 h-3.5" /></button>
                  </div>
                </div>
              </div>
            </section>

            <div class="space-y-4">
              <section class="rounded-2xl bg-white border border-[#EAEAEF] overflow-hidden" :class="mobileTab === 'tasks' ? '' : 'hidden lg:block'">
                <div class="px-4 py-3 border-b border-[#F1F1F3] flex items-center justify-between"><span class="text-[13px] font-semibold text-[#111113]">{{ $t('tasks.0025') }}</span><span class="text-[11px] text-[#8A8A93] tabular-nums">{{ activeTaskCount }}{{ $t('agents.0402') }}</span></div>
                <div v-if="!data.active_tasks.length" class="py-8 text-center text-xs text-[#8A8A93]">{{ $t('tasks.0056') }}</div>
                <button v-for="t in data.active_tasks" :key="t.id" class="w-full text-left px-4 py-3 border-b border-[#F1F1F3] last:border-0 pressable hover:bg-[#FAFAFB] transition-colors" @click="emit('openChannelTask', t.channel_id)">
                  <div class="flex items-start justify-between gap-2"><span class="text-[12.5px] font-medium text-[#111113] truncate">#{{ t.id }} {{ t.title }}</span><span class="text-[10.5px] px-1.5 py-0.5 rounded-md font-medium shrink-0" :class="t.status === 'running' ? 'bg-[#F1F1F3] text-[#111113]' : 'bg-[#FEF3C7] text-[#92400E]'">{{ t.status === 'running' ? $t('tasks.0057') + t.progress + '%' : t.status === 'waiting_human' ? $t('tasks.0414') : $t('tasks.0058') }}</span></div>
                  <div class="mt-1 flex items-center justify-between gap-2 text-[11px] text-[#8A8A93]"><span class="truncate">{{ channelName(t.channel_id) }} · {{ agentHandle(t.assignee_agent_id, t.assignee_handle) }}</span><span class="shrink-0 tabular-nums">{{ timeAgo(t.updated_at) }}</span></div>
                </button>
              </section>

              <section class="rounded-2xl bg-white border border-[#EAEAEF] overflow-hidden" :class="mobileTab === 'jobs' ? '' : 'hidden lg:block'">
                <div class="px-4 py-3 border-b border-[#F1F1F3] flex items-center justify-between"><span class="text-[13px] font-semibold text-[#111113]">{{ $t('tasks.0051') }}</span><span class="text-[11px] text-[#8A8A93]">{{ $t('tasks.0059') }}</span></div>
                <div v-if="!data.upcoming_jobs.length" class="py-8 text-center text-xs text-[#8A8A93]">{{ $t('tasks.0060') }}</div>
                <button v-for="j in data.upcoming_jobs" :key="j.id" class="w-full text-left px-4 py-2.5 border-b border-[#F1F1F3] last:border-0 pressable hover:bg-[#FAFAFB] transition-colors" @click="emit('openChat', j.channel_id)">
                  <div class="flex items-center justify-between gap-2"><span class="text-[12.5px] font-medium text-[#111113] truncate">{{ j.title }}</span><span class="text-[11px] font-mono tabular-nums shrink-0" :class="j.last_status === 'error' ? 'text-[#EF4444]' : 'text-[#8A8A93]'">{{ nextRun(j.next_run_at) }}</span></div>
                  <div class="mt-0.5 text-[11px] text-[#8A8A93] truncate">{{ channelName(j.channel_id) }}<span v-if="j.last_error" class="text-[#EF4444]"> · {{ j.last_error }}</span></div>
                </button>
              </section>
            </div>
          </div>

          <section data-testid="overview-api-access" class="rounded-2xl bg-white border border-[#EAEAEF] overflow-hidden" :class="mobileTab === 'api' ? '' : 'hidden lg:block'">
            <div class="px-4 py-3 border-b border-[#F1F1F3] flex items-center justify-between"><span class="text-[13px] font-semibold text-[#111113]">{{ $t('layout.0123') }}</span><span class="text-[11px] text-[#8A8A93]">{{ $t('layout.0127') }}</span></div>
            <div v-if="!agents.length" class="py-8 text-center text-xs text-[#8A8A93]">{{ $t('tasks.0054') }}</div>
            <div v-else class="grid sm:grid-cols-2 xl:grid-cols-4">
              <AgentApiAccessPanel
                v-for="a in agents"
                :key="a.id"
                embedded
                class="border-t border-[#F1F1F3] first:border-t-0 sm:[&:nth-child(2)]:border-t-0 sm:odd:border-r xl:[&:nth-child(-n+4)]:border-t-0 xl:border-r xl:[&:nth-child(4n)]:border-r-0"
                :agent-id="a.id"
                :agent-name="a.display_name"
                :agent-handle="a.handle"
                @toast="emit('toast', $event)"
              />
            </div>
          </section>

          <GlobalRulesEditor data-testid="overview-global-rules" :class="mobileTab === 'rules' ? '' : 'hidden lg:block'" @toast="emit('toast', $event)" />

          <IdeaCardsStrip :agents="agents" @toast="emit('toast', $event)" />
        </template>
      </div>
    </div>
    <FleetMemoryModal :open="memoryOpen" :agents="agents" @close="memoryOpen = false" @toast="emit('toast', $event)" />
    <FleetGalleryModal :open="galleryOpen" :agents="agents" @close="galleryOpen = false" @toast="emit('toast', $event)" />
    <FleetEmailInboxModal :open="emailOpen" @close="emailOpen = false" @toast="emit('toast', $event)" />
    <AgentQuotaCenter :open="quotaOpen" :initial-agent-id="quotaAgentId" @close="quotaOpen = false" />
  </main>
</template>
