<script setup lang="ts">import { t as i18nText } from '@/i18n'

import { computed, ref } from 'vue'
import { Brain, Cpu, Globe, MessageCircle, Monitor, MoreHorizontal, Settings2 } from 'lucide-vue-next'
import AgentQuotaInline from '@/components/agents/AgentQuotaInline.vue'
import AgentAvatar from '@/components/shared/AgentAvatar.vue'
import type { AgentHealthResultOut, AgentOut } from '@/types/muse'

const props = defineProps<{ agent: AgentOut; health?: AgentHealthResultOut }>()
const emit = defineEmits<{
  (e: 'openDm', agentId: number): void
  (e: 'editAgent', agent: AgentOut): void
  (e: 'cloudLogin', agent: AgentOut): void
  (e: 'browseAgent', agent: AgentOut): void
  (e: 'openVmScreen', agent: AgentOut): void
  (e: 'openWorkspaceFiles', agent: AgentOut): void
  (e: 'openQuota', agentId: number): void
  (e: 'openFleetControl', agent: AgentOut): void
}>()

const menuOpen = ref(false)
const isDirect = computed(() => props.agent.transport === 'muse_direct')
const isExpired = computed(() => props.agent.status === 'auth_expired')
const statusBadge = computed(() => {
  const status = props.agent.status
  if (status === 'auth_expired') return { text: i18nText("agents.0052"), textCls: 'text-[#DC2626]', dot: 'bg-[#EF4444]' }
  if (status === 'working' || status === 'thinking' || status === 'discussing') return { text: i18nText("agents.0053"), textCls: 'text-[#2563EB]', dot: 'bg-[#2563EB] animate-pulse' }
  if (status === 'waiting_human') return { text: i18nText("agents.0054"), textCls: 'text-[#D97706]', dot: 'bg-[#F59E0B]' }
  if (status === 'pending_handshake') return { text: i18nText("agents.0055"), textCls: 'text-[#6E6E77]', dot: 'bg-[#A1A1AA]' }
  if (status === 'offline') return { text: i18nText("agents.0056"), textCls: 'text-[#8A8A93]', dot: 'bg-[#D4D4D8]' }
  return { text: i18nText("agents.0057"), textCls: 'text-[#52525B]', dot: 'bg-[#10B981]' }
})
const avatarTone = computed(() => [
  'bg-[#ECEEF2] text-[#27272A] dark:bg-[#24262E] dark:text-[#E4E4E7]',
  'bg-[#EBF2EE] text-[#1F4A37] dark:bg-[#1C2A24] dark:text-[#A7F3D0]',
  'bg-[#F3EFE9] text-[#614223] dark:bg-[#2B241C] dark:text-[#FDE68A]',
  'bg-[#EFECF6] text-[#433075] dark:bg-[#252033] dark:text-[#DDD6FE]',
  'bg-[#EAF0F6] text-[#1D3E63] dark:bg-[#1C2533] dark:text-[#BFDBFE]',
][props.agent.id % 5])
const transportText = computed(() => {
  if (isDirect.value) return props.agent.approval_policy === 'yolo' ? i18nText('agents.0058') : i18nText('agents.0059')
  if (props.agent.transport === 'hosted') return i18nText('agents.0926')
  if (props.agent.transport === 'external_mcp') return 'MCP'
  if (props.agent.transport === 'external_poll') return 'Poll'
  if (props.agent.transport === 'external_ws') return 'WebSocket'
  return props.agent.transport
})
const apiKeyText = computed(() => props.agent.has_llm_api_key ? i18nText('agents.0927') : i18nText('agents.0928'))

function pick(action: 'login' | 'edit' | 'browse') {
  menuOpen.value = false
  if (action === 'login') emit('cloudLogin', props.agent)
  else if (action === 'edit') emit('editAgent', props.agent)
  else emit('browseAgent', props.agent)
}
</script>

<template>
  <article class="rounded-2xl bg-white border border-[#EAEAEF] hover:border-[#D0D0D8] hover:shadow-[0_6px_20px_rgba(0,0,0,0.04)] p-4 flex flex-col gap-3 transition-[border-color,box-shadow]">
    <div class="flex items-start justify-between gap-2">
      <div class="flex items-center gap-3 min-w-0">
        <div class="relative w-10 h-10 shrink-0">
          <AgentAvatar :agent-id="agent.id" :name="agent.display_name" :tone-class="avatarTone" :agent-status="agent.status" :agent-step="agent.current_step" :agent-progress="agent.progress" :custom-avatar-url="agent.custom_avatar_url" :enable-native="isDirect" class="w-10 h-10 rounded-xl text-[13px] font-semibold ring-1 ring-black/[0.06]" />
          <span class="absolute -bottom-0.5 -right-0.5 w-2.5 h-2.5 rounded-full ring-2 ring-white" :class="statusBadge.dot" />
        </div>
        <div class="min-w-0">
          <div class="text-[14.5px] font-semibold text-[#111113] tracking-[-0.01em] truncate">{{ agent.display_name }}</div>
          <div class="text-[11.5px] text-[#8A8A93] truncate mt-0.5">
            <span class="font-mono">@{{ agent.handle }}</span>
            <span class="mx-1 text-[#D4D4D8]">·</span>
            <span>{{ agent.role || 'member' }}</span>
          </div>
        </div>
      </div>
      <div class="flex items-center gap-1 shrink-0">
        <span class="text-[11px] font-medium inline-flex items-center gap-1.5 whitespace-nowrap pr-1" :class="statusBadge.textCls">
          <span class="w-1.5 h-1.5 rounded-full" :class="statusBadge.dot" />{{ statusBadge.text }}
        </span>
        <div class="relative">
          <button type="button" :title="$t('common.0151')" class="w-7 h-7 rounded-lg text-[#8A8A93] hover:text-[#111113] hover:bg-[#F4F4F5] flex items-center justify-center pressable" @click="menuOpen = !menuOpen" :aria-label="$t('common.0151')">
            <MoreHorizontal class="w-4 h-4" />
          </button>
          <div v-if="menuOpen" class="fixed inset-0 z-30" @click="menuOpen = false" />
          <div v-if="menuOpen" class="absolute right-0 top-8 z-40 w-40 rounded-xl border border-[#E4E4E8] bg-white/95 backdrop-blur shadow-[0_10px_30px_rgba(0,0,0,0.08)] p-1 text-xs animate-popover">
            <button v-if="isDirect" type="button" class="w-full px-2.5 py-2 rounded-lg text-left hover:bg-[#F4F4F5] text-[#111113] flex items-center gap-2" @click="pick('login')"><Globe class="w-3.5 h-3.5 text-[#6E6E77]" />{{ $t('agents.0028') }}</button>
            <button type="button" class="w-full px-2.5 py-2 rounded-lg text-left hover:bg-[#F4F4F5] text-[#111113] flex items-center gap-2" @click="pick('edit')"><Settings2 class="w-3.5 h-3.5 text-[#6E6E77]" />{{ $t('agents.0060') }}</button>
            <button v-if="isDirect" type="button" class="w-full px-2.5 py-2 rounded-lg text-left hover:bg-[#F4F4F5] text-[#111113] flex items-center gap-2" @click="pick('browse')"><Globe class="w-3.5 h-3.5 text-[#6E6E77]" />{{ $t('agents.0061') }}</button>
          </div>
        </div>
      </div>
    </div>

    <p class="text-[12.5px] leading-relaxed line-clamp-2 min-h-[38px]" :class="agent.system_prompt?.trim() ? 'text-[#52525B]' : 'text-[#A1A1AA]'">
      {{ agent.system_prompt?.trim() || $t('agents.0062') }}
    </p>

    <div class="flex items-center gap-1.5 text-[11px] text-[#8A8A93]">
      <span>{{ transportText }}</span>
      <span v-if="!isDirect && agent.transport === 'hosted'" class="text-[#A1A1AA]">· {{ apiKeyText }}</span>
      <span class="text-[#D4D4D8]">·</span>
      <span>{{ agent.muse_proxy_url ? $t('agents.0063') : $t('agents.0064') }}</span>
      <span v-if="!isDirect && agent.transport === 'hosted' && agent.model_id" class="ml-1 max-w-[140px] truncate rounded-full bg-[#ECFDF5] px-2 py-0.5 font-mono text-[10.5px] text-[#047857]">{{ agent.model_id }}</span>
    </div>

    <AgentQuotaInline v-if="isDirect && agent.has_muse_cookie" :agent-id="agent.id" @open-detail="emit('openQuota', agent.id)" />

    <div v-if="health" class="text-[11px] px-2.5 py-1.5 rounded-xl flex items-center justify-between gap-2" :class="health.ok ? 'bg-[#ECFDF5] text-[#047857]' : health.refreshed ? 'bg-[#EFF6FF] text-[#1D4ED8]' : 'bg-[#FEF2F2] text-[#DC2626]'">
      <span class="truncate">{{ health.ok ? $t('agents.0065') : health.refreshed ? $t('agents.0066') : (health.error || health.status) }}</span>
      <span v-if="health.latency_ms" class="font-mono tabular-nums shrink-0">{{ health.latency_ms }}ms</span>
    </div>

    <div class="mt-auto pt-3 border-t border-[#F1F1F3] space-y-2 text-xs">
      <template v-if="isExpired">
        <button v-if="isDirect" type="button" class="w-full h-9 rounded-xl bg-[#EF4444] hover:bg-[#DC2626] text-white font-medium pressable inline-flex items-center justify-center gap-1.5 whitespace-nowrap" @click="emit('cloudLogin', agent)">
          <Globe class="w-3.5 h-3.5 shrink-0" />{{ $t('agents.0067') }}</button>
        <div class="flex items-center gap-2">
          <button type="button" class="flex-1 h-8 rounded-xl bg-[#F4F4F5] hover:bg-[#EAEAEF] text-[#111113] font-medium pressable inline-flex items-center justify-center gap-1.5 whitespace-nowrap" @click="emit('openDm', agent.id)">
            <MessageCircle class="w-3.5 h-3.5 shrink-0" />{{ $t('agents.0068') }}</button>
          <button type="button" class="flex-1 h-8 rounded-xl text-[#6E6E77] hover:bg-[#F4F4F5] hover:text-[#111113] pressable inline-flex items-center justify-center gap-1.5 whitespace-nowrap" @click="emit('editAgent', agent)">
            <Settings2 class="w-3.5 h-3.5 shrink-0" />{{ $t('agents.0069') }}</button>
        </div>
      </template>
      <template v-else>
        <div class="flex items-center gap-2">
          <button type="button" class="flex-1 h-9 rounded-xl bg-[#18181B] hover:bg-[#27272A] text-white font-medium pressable inline-flex items-center justify-center gap-1.5 whitespace-nowrap" @click="emit('openDm', agent.id)">
            <MessageCircle class="w-3.5 h-3.5 shrink-0" />{{ $t('agents.0068') }}</button>
          <button v-if="isDirect" type="button" :title="$t('agents.0876')" class="h-9 px-3.5 rounded-xl bg-[#F4F4F5] hover:bg-[#EAEAEF] text-[#111113] font-medium pressable inline-flex items-center justify-center gap-1.5 whitespace-nowrap" @click="emit('openVmScreen', agent)">
            <Monitor class="w-3.5 h-3.5 shrink-0 text-[#52525B]" />{{ $t('agents.0070') }}</button>
          <button v-else type="button" class="h-9 px-3.5 rounded-xl bg-[#F4F4F5] hover:bg-[#EAEAEF] text-[#111113] font-medium pressable inline-flex items-center justify-center gap-1.5 whitespace-nowrap" @click="emit('editAgent', agent)">
            <Settings2 class="w-3.5 h-3.5 shrink-0 text-[#52525B]" />{{ $t('agents.0069') }}</button>
        </div>
        <div v-if="isDirect" class="flex items-center gap-1 text-[11.5px] text-[#6E6E77]">
          <button type="button" :title="$t('agents.0877')" class="flex-1 h-7 rounded-lg hover:bg-[#F4F4F5] hover:text-[#111113] pressable inline-flex items-center justify-center gap-1 whitespace-nowrap" @click="emit('openFleetControl', agent)">
            <Cpu class="w-3.5 h-3.5 shrink-0" />{{ $t('agents.0071') }}</button>
          <span class="text-[#E4E4E8]">|</span>
          <button type="button" :title="$t('agents.0878')" class="flex-1 h-7 rounded-lg hover:bg-[#F4F4F5] hover:text-[#111113] pressable inline-flex items-center justify-center gap-1 whitespace-nowrap" @click="emit('openWorkspaceFiles', agent)">
            <Brain class="w-3.5 h-3.5 shrink-0" />{{ $t('agents.0072') }}</button>
        </div>
      </template>
    </div>
  </article>
</template>
