<script setup lang="ts">import { t as i18nText } from '@/i18n'

import { computed, ref, watch } from 'vue'
import { Plus, HeartPulse, Search, MoreHorizontal, Gauge, Gift, Users, Sparkles, Settings, BrainCircuit, Image, Mail, KeyRound } from 'lucide-vue-next'
import { agentApi } from '@/api/agents'
import { ApiError } from '@/api/client'
import AgentCard from '@/components/agents/AgentCard.vue'
import FleetProfileModal from '@/components/agents/FleetProfileModal.vue'
import FleetControlDrawer from '@/components/agents/FleetControlDrawer.vue'
import FleetEmailInboxModal from '@/components/agents/FleetEmailInboxModal.vue'
import FleetGalleryModal from '@/components/agents/FleetGalleryModal.vue'
import FleetMemoryModal from '@/components/agents/FleetMemoryModal.vue'
import AgentQuotaCenter from '@/components/agents/AgentQuotaCenter.vue'
import AgentInviteCenter from '@/components/agents/AgentInviteCenter.vue'
import MuseAccountCenter from '@/components/agents/MuseAccountCenter.vue'
import type { AgentHealthResultOut, AgentOut } from '@/types/muse'
import { useClientPager } from '@/composables/useClientPager'
import ListPager from '@/components/shared/ListPager.vue'

const props = defineProps<{ agents: AgentOut[]; onlineCount: number }>()
const emit = defineEmits<{
  (e: 'addAgent'): void
  (e: 'openDm', agentId: number): void
  (e: 'editAgent', agent: AgentOut): void
  (e: 'cloudLogin', agent: AgentOut): void
  (e: 'browseAgent', agent: AgentOut): void
  (e: 'openVmScreen', agent: AgentOut): void
  (e: 'openWorkspaceFiles', agent: AgentOut): void
  (e: 'openSettings'): void
  (e: 'goRoles'): void
  (e: 'toast', payload: { text: string; tone: 'info' | 'success' | 'error' }): void
  (e: 'refreshed'): void
}>()

const checkingHealth = ref(false)
const fleetProfileOpen = ref(false)
const quotaCenterOpen = ref(false)
const quotaCenterAgentId = ref<number | null>(null)
const inviteCenterOpen = ref(false)
const memoryOpen = ref(false)
const galleryOpen = ref(false)
const emailOpen = ref(false)
const fleetControlOpen = ref(false)
const accountsOpen = ref(false)
const fleetControlAgentId = ref<number | null>(null)
const toolsOpen = ref(false)
const healthMap = ref<Record<number, AgentHealthResultOut>>({})
const search = ref('')
const statusFilter = ref<'all' | 'online' | 'busy' | 'error'>('all')
const filters = [
  { key: 'all' as const, label: i18nText("agents.0104") },
  { key: 'online' as const, label: i18nText("agents.0089") },
  { key: 'busy' as const, label: i18nText("agents.0053") },
  { key: 'error' as const, label: i18nText("agents.0105") },
]
const filteredAgents = computed(() => {
  const query = search.value.trim().toLowerCase()
  return props.agents.filter((agent) => {
    const matchesQuery = !query || [agent.display_name, agent.handle, agent.role].some((value) => value.toLowerCase().includes(query))
    const status = agent.status
    const matchesStatus = statusFilter.value === 'all'
      || (statusFilter.value === 'online' && ['idle', 'thinking', 'working', 'discussing', 'waiting_human'].includes(status))
      || (statusFilter.value === 'busy' && ['thinking', 'working', 'discussing'].includes(status))
      || (statusFilter.value === 'error' && ['auth_expired', 'offline'].includes(status))
    return matchesQuery && matchesStatus
  })
})
const pager = useClientPager(filteredAgents, 12)
watch([search, statusFilter], () => pager.reset())

function openFleetControl(agent: AgentOut) {
  fleetControlAgentId.value = agent.id
  fleetControlOpen.value = true
}
function openQuotaCenter(agentId?: number) {
  quotaCenterAgentId.value = agentId ?? null
  quotaCenterOpen.value = true
}
function openTool(tool: 'quota' | 'invite' | 'fleet' | 'roles' | 'settings' | 'memory' | 'gallery' | 'email' | 'accounts') {
  toolsOpen.value = false
  if (tool === 'quota') openQuotaCenter()
  else if (tool === 'invite') inviteCenterOpen.value = true
  else if (tool === 'fleet') fleetProfileOpen.value = true
  else if (tool === 'memory') memoryOpen.value = true
  else if (tool === 'gallery') galleryOpen.value = true
  else if (tool === 'email') emailOpen.value = true
  else if (tool === 'accounts') accountsOpen.value = true
  else if (tool === 'roles') emit('goRoles')
  else emit('openSettings')
}
defineExpose({ openTool })
async function runHealthCheck() {
  if (checkingHealth.value) return
  checkingHealth.value = true
  try {
    const res = await agentApi.healthCheck(true)
    const next: Record<number, AgentHealthResultOut> = {}
    for (const row of res.results || []) next[row.agent_id] = row
    healthMap.value = next
    const okCount = (res.results || []).filter((row) => row.ok || row.refreshed).length
    emit('toast', { text: i18nText("agents.0106", { 0: okCount, "1": res.checked }), tone: okCount === res.checked ? 'success' : 'info' })
    emit('refreshed')
  } catch (err) {
    emit('toast', { text: err instanceof ApiError ? err.message : i18nText("agents.0107"), tone: 'error' })
  } finally {
    checkingHealth.value = false
  }
}
</script>

<template>
  <main class="flex-1 min-w-0 flex flex-col bg-[#F7F7F8] overflow-hidden">
    <header class="h-[56px] px-3.5 sm:px-6 bg-white/90 backdrop-blur-md border-b border-[#ECECEF] flex items-center justify-between gap-2 shrink-0">
      <div class="min-w-0 flex-1 flex items-baseline gap-2.5">
        <h1 class="text-[15px] font-semibold text-[#111113] tracking-[-0.01em] truncate">{{ $t('agents.0108') }}</h1>
        <span class="text-[11.5px] text-[#8A8A93] tabular-nums shrink-0">{{ onlineCount }}/{{ agents.length }}{{ $t('agents.0089') }}</span>
      </div>
      <div class="flex items-center gap-1.5 shrink-0">
        <button :disabled="checkingHealth" :title="$t('agents.0880')" class="h-8 px-2.5 rounded-xl bg-[#F4F4F5] hover:bg-[#EAEAEF] text-[#111113] disabled:opacity-50 disabled:cursor-not-allowed text-xs font-medium pressable inline-flex items-center justify-center gap-1.5" @click="runHealthCheck">
          <HeartPulse class="w-3.5 h-3.5 text-[#52525B]" :class="{ 'animate-pulse': checkingHealth }" /><span class="hidden sm:inline">{{ checkingHealth ? $t('agents.0109') : $t('agents.0110') }}</span>
        </button>
        <div class="relative hidden md:block">
          <button type="button" data-testid="agent-directory-more" aria-haspopup="menu" :aria-expanded="toolsOpen" class="h-8 px-2.5 rounded-xl border border-[#E4E4E8] bg-white pressable text-[#52525B] hover:text-[#111113] hover:border-[#C7C7D1] inline-flex items-center justify-center gap-1" @click="toolsOpen = !toolsOpen">
            <MoreHorizontal class="w-3.5 h-3.5" /><span class="text-xs font-medium whitespace-nowrap">{{ $t('agents.0111') }}</span>
          </button>
          <div v-if="toolsOpen" class="fixed inset-0 z-30" @click="toolsOpen = false" />
          <div v-if="toolsOpen" data-testid="agent-directory-more-menu" role="menu" class="absolute right-0 top-10 z-40 w-48 rounded-xl border border-[#E4E4E8] bg-white/95 backdrop-blur shadow-[0_10px_30px_rgba(0,0,0,0.08)] p-1 text-xs animate-popover">
            <button type="button" role="menuitem" class="w-full px-2.5 py-2 rounded-lg text-left hover:bg-[#F4F4F5] text-[#111113] flex items-center gap-2" @click="openTool('quota')"><Gauge class="w-3.5 h-3.5 text-[#6E6E77]" />{{ $t('agents.0112') }}</button>
            <button type="button" role="menuitem" class="w-full px-2.5 py-2 rounded-lg text-left hover:bg-[#F4F4F5] text-[#111113] flex items-center gap-2" @click="openTool('invite')"><Gift class="w-3.5 h-3.5 text-[#6E6E77]" />{{ $t('agents.0113') }}</button>
            <button type="button" role="menuitem" class="w-full px-2.5 py-2 rounded-lg text-left hover:bg-[#F4F4F5] text-[#111113] flex items-center gap-2" @click="openTool('fleet')"><Users class="w-3.5 h-3.5 text-[#6E6E77]" />{{ $t('agents.0114') }}</button>
            <button type="button" role="menuitem" class="w-full px-2.5 py-2 rounded-lg text-left hover:bg-[#F4F4F5] text-[#111113] flex items-center gap-2" @click="openTool('accounts')"><KeyRound class="w-3.5 h-3.5 text-[#6E6E77]" />{{ $t('agents.0203') }}</button>
            <div class="my-1 border-t border-[#F1F1F3]" />
            <button type="button" role="menuitem" class="w-full px-2.5 py-2 rounded-lg text-left hover:bg-[#F4F4F5] text-[#111113] flex items-center gap-2" @click="openTool('memory')"><BrainCircuit class="w-3.5 h-3.5 text-[#6E6E77]" />{{ $t('agents.0115') }}</button>
            <button type="button" role="menuitem" class="w-full px-2.5 py-2 rounded-lg text-left hover:bg-[#F4F4F5] text-[#111113] flex items-center gap-2" @click="openTool('gallery')"><Image class="w-3.5 h-3.5 text-[#6E6E77]" />{{ $t('agents.0116') }}</button>
            <button type="button" role="menuitem" class="w-full px-2.5 py-2 rounded-lg text-left hover:bg-[#F4F4F5] text-[#111113] flex items-center gap-2" @click="openTool('email')"><Mail class="w-3.5 h-3.5 text-[#6E6E77]" />{{ $t('agents.0117') }}</button>
            <div class="my-1 border-t border-[#F1F1F3]" />
            <button type="button" role="menuitem" class="w-full px-2.5 py-2 rounded-lg text-left hover:bg-[#F4F4F5] text-[#111113] flex items-center gap-2" @click="openTool('roles')"><Sparkles class="w-3.5 h-3.5 text-[#6E6E77]" />{{ $t('agents.0118') }}</button>
            <button type="button" role="menuitem" class="w-full px-2.5 py-2 rounded-lg text-left hover:bg-[#F4F4F5] text-[#111113] flex items-center gap-2" @click="openTool('settings')"><Settings class="w-3.5 h-3.5 text-[#6E6E77]" />{{ $t('agents.0119') }}</button>
          </div>
        </div>
        <button type="button" class="h-8 px-3 rounded-xl bg-[#18181B] hover:bg-[#27272A] text-white text-xs font-medium pressable inline-flex items-center justify-center gap-1 whitespace-nowrap" @click="emit('addAgent')">
          <Plus class="w-3.5 h-3.5" /><span class="hidden sm:inline">{{ $t('agents.0120') }}</span><span class="sm:hidden">{{ $t('agents.0121') }}</span>
        </button>
      </div>
    </header>

    <div class="px-3.5 sm:px-6 pt-4 pb-1 shrink-0">
      <div class="max-w-6xl mx-auto flex flex-col sm:flex-row sm:items-center gap-2.5">
        <div class="relative flex-1 min-w-0">
          <Search class="w-3.5 h-3.5 text-[#8A8A93] absolute left-3 top-1/2 -translate-y-1/2" />
          <input v-model="search" type="search" :placeholder="$t('agents.0881')" class="w-full h-9 pl-9 pr-3 rounded-xl border border-[#E6E6EA] bg-white focus:border-[#C7C7D1] focus:outline-none text-[15px] sm:text-xs text-[#111113] placeholder:text-[#8A8A93]" />
        </div>
        <div class="inline-flex items-center p-0.5 rounded-xl bg-[#ECECEF] overflow-x-auto no-scrollbar self-start sm:self-auto">
          <button v-for="item in filters" :key="item.key" type="button" class="h-8 px-3 rounded-lg text-xs font-medium shrink-0 pressable transition-colors" :class="statusFilter === item.key ? 'bg-white text-[#111113] shadow-[0_1px_2px_rgba(0,0,0,0.06)]' : 'text-[#6E6E77] hover:text-[#111113]'" @click="statusFilter = item.key">
            {{ item.label }}
          </button>
        </div>
      </div>
    </div>

    <div class="flex-1 overflow-y-auto feishu-scroll px-3.5 py-4 sm:px-6">
      <div v-if="agents.length === 0" class="max-w-md mx-auto mt-16 p-8 rounded-2xl bg-white border border-[#EAEAEF] text-center space-y-3">
        <p class="text-sm font-semibold text-[#111113]">{{ $t('agents.0122') }}</p>
        <p class="text-xs text-[#8A8A93]">{{ $t('agents.0123') }}</p>
        <button class="px-4 py-2 rounded-xl bg-[#18181B] text-white text-xs font-medium" @click="emit('addAgent')">{{ $t('agents.0124') }}</button>
      </div>
      <div v-else-if="filteredAgents.length === 0" class="max-w-md mx-auto mt-16 p-8 rounded-2xl bg-white border border-[#EAEAEF] text-center space-y-3">
        <p class="text-sm font-semibold text-[#111113]">{{ $t('agents.0125') }}</p>
        <button class="px-4 py-2 rounded-xl border border-[#E4E4E8] text-xs text-[#111113]" @click="search = ''; statusFilter = 'all'">{{ $t('agents.0126') }}</button>
      </div>
      <div v-else class="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-4 max-w-6xl mx-auto">
        <AgentCard
          v-for="agent in pager.items.value"
          :key="agent.id"
          :agent="agent"
          :health="healthMap[agent.id]"
          @open-dm="emit('openDm', $event)"
          @edit-agent="emit('editAgent', $event)"
          @cloud-login="emit('cloudLogin', $event)"
          @browse-agent="emit('browseAgent', $event)"
          @open-vm-screen="emit('openVmScreen', $event)"
          @open-workspace-files="emit('openWorkspaceFiles', $event)"
          @open-quota="openQuotaCenter"
          @open-fleet-control="openFleetControl"
        />
      </div>
      <ListPager class="max-w-6xl mx-auto" :page="pager.page.value" :pages="pager.pages.value" @prev="pager.prev()" @next="pager.next()" />
    </div>

    <FleetMemoryModal :open="memoryOpen" :agents="agents" @close="memoryOpen = false" @toast="emit('toast', $event)" />
    <FleetGalleryModal :open="galleryOpen" :agents="agents" @close="galleryOpen = false" @toast="emit('toast', $event)" />
    <FleetEmailInboxModal :open="emailOpen" @close="emailOpen = false" @toast="emit('toast', $event)" />
    <FleetControlDrawer :open="fleetControlOpen" :agents="agents" :initial-agent-id="fleetControlAgentId" @close="fleetControlOpen = false" @toast="emit('toast', $event)" />
    <FleetProfileModal :open="fleetProfileOpen" :agents="agents" @close="fleetProfileOpen = false" @toast="emit('toast', $event)" />
    <AgentQuotaCenter :open="quotaCenterOpen" :initial-agent-id="quotaCenterAgentId" @close="quotaCenterOpen = false" />
    <AgentInviteCenter :open="inviteCenterOpen" @close="inviteCenterOpen = false" />
    <MuseAccountCenter :open="accountsOpen" :agents="agents" @close="accountsOpen = false" @cloud-login="emit('cloudLogin', $event)" @edit-agent="emit('editAgent', $event)" />
  </main>
</template>
