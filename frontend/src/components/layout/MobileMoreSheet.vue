<script setup lang="ts">import { t as i18nText, useI18n } from '@/i18n'

import { nextTick, ref, watch } from 'vue'
import { confirmDialog } from '@/composables/useConfirm'
import {
  BrainCircuit, Gauge, Gift, Image, Languages, LogOut, Mail, Monitor, Moon,
  Settings, SlidersHorizontal, Sparkles, Sun, Users, X,
} from 'lucide-vue-next'
import { themeLabel, useTheme } from '@/composables/useTheme'
import AgentQuotaCenter from '@/components/agents/AgentQuotaCenter.vue'
import AgentInviteCenter from '@/components/agents/AgentInviteCenter.vue'
import FleetControlDrawer from '@/components/agents/FleetControlDrawer.vue'
import FleetEmailInboxModal from '@/components/agents/FleetEmailInboxModal.vue'
import FleetGalleryModal from '@/components/agents/FleetGalleryModal.vue'
import FleetMemoryModal from '@/components/agents/FleetMemoryModal.vue'
import FleetProfileModal from '@/components/agents/FleetProfileModal.vue'
import type { AgentOut } from '@/types/muse'
import { useMobileLayer, useOverlayLayer } from '@/components/layout/overlayLayer'

const props = defineProps<{ open: boolean; agents: AgentOut[] }>()
const emit = defineEmits<{
  (e: 'close'): void
  (e: 'selectNav', section: 'roles'): void
  (e: 'openSettings'): void
  (e: 'logout'): void
  (e: 'toast', payload: { text: string; tone: 'info' | 'success' | 'error' }): void
}>()

const { theme, cycleTheme } = useTheme()
const { toggleLocale } = useI18n()
const activePanel = ref<'' | 'quota' | 'invite' | 'fleet' | 'memory' | 'gallery' | 'email' | 'control'>('')
const rootRef = ref<HTMLElement | null>(null)
const panelRef = ref<HTMLElement | null>(null)
const isMobile = useMobileLayer()

useOverlayLayer({
  isOpen: () => props.open,
  enabled: isMobile,
  root: () => rootRef.value,
  dismiss: () => emit('close'),
})

watch(
  () => props.open,
  (open) => {
    if (open) nextTick(() => panelRef.value?.focus({ preventScroll: true }))
  },
)

function openPanel(panel: typeof activePanel.value) {
  emit('close')
  activePanel.value = panel
}

async function requestLogout() {
  if (!await confirmDialog(i18nText("layout.0027"))) return
  emit('close')
  emit('logout')
}
</script>

<template>
  <div v-if="open" ref="rootRef" class="md:hidden fixed inset-0 z-[70]">
    <div class="absolute inset-0 bg-black/40 backdrop-blur-[1px]" @click="emit('close')" />
    <section
      ref="panelRef"
      role="dialog"
      aria-modal="true"
      :aria-label="$t('agents.0111')"
      tabindex="-1"
      class="absolute inset-x-0 bottom-0 max-h-[85dvh] rounded-t-2xl border-t border-[#EAEAEF] bg-white shadow-2xl safe-bottom flex flex-col overflow-hidden animate-sheet focus:outline-none"
    >
      <div class="flex justify-center pt-2 pb-1 shrink-0"><span class="w-9 h-1 rounded-full bg-[#E4E4E8]" /></div>
      <header class="flex items-center justify-between px-4 h-11 border-b border-[#EAEAEF] shrink-0">
        <h2 class="text-[15px] font-semibold text-[#111113]">{{ $t('layout.0028') }}</h2>
        <button class="w-10 h-10 -mr-2 flex items-center justify-center rounded-lg text-[#52525B] pressable" :aria-label="$t('vm.0037')" @click="emit('close')" :title="$t('vm.0037')">
          <X class="w-4 h-4" />
        </button>
      </header>
      <div class="flex-1 overflow-y-auto feishu-scroll p-3 space-y-3">
        <div class="grid grid-cols-2 gap-2">
          <button class="min-h-[52px] px-3 py-2.5 rounded-xl bg-[#FAFAFB] border border-[#EAEAEF] flex items-center gap-2.5 text-left pressable active:bg-[#F4F4F5]" @click="openPanel('control')">
            <SlidersHorizontal class="w-4 h-4 text-[#52525B] shrink-0" />
            <div class="min-w-0"><div class="text-[13px] font-medium text-[#111113] truncate">{{ $t('layout.0029') }}</div><div class="text-[10px] text-[#8A8A93] truncate">{{ $t('layout.0030') }}</div></div>
          </button>
          <button class="min-h-[52px] px-3 py-2.5 rounded-xl bg-[#FAFAFB] border border-[#EAEAEF] flex items-center gap-2.5 text-left pressable active:bg-[#F4F4F5]" @click="openPanel('gallery')">
            <Image class="w-4 h-4 text-[#52525B] shrink-0" />
            <div class="min-w-0"><div class="text-[13px] font-medium text-[#111113] truncate">{{ $t('layout.0031') }}</div><div class="text-[10px] text-[#8A8A93] truncate">{{ $t('layout.0032') }}</div></div>
          </button>
          <button class="min-h-[52px] px-3 py-2.5 rounded-xl bg-[#FAFAFB] border border-[#EAEAEF] flex items-center gap-2.5 text-left pressable active:bg-[#F4F4F5]" @click="openPanel('email')">
            <Mail class="w-4 h-4 text-[#52525B] shrink-0" />
            <div class="min-w-0"><div class="text-[13px] font-medium text-[#111113] truncate">{{ $t('agents.0117') }}</div><div class="text-[10px] text-[#8A8A93] truncate">{{ $t('layout.0033') }}</div></div>
          </button>
          <button class="min-h-[52px] px-3 py-2.5 rounded-xl bg-[#FAFAFB] border border-[#EAEAEF] flex items-center gap-2.5 text-left pressable active:bg-[#F4F4F5]" @click="openPanel('memory')">
            <BrainCircuit class="w-4 h-4 text-[#52525B] shrink-0" />
            <div class="min-w-0"><div class="text-[13px] font-medium text-[#111113] truncate">{{ $t('agents.0115') }}</div><div class="text-[10px] text-[#8A8A93] truncate">{{ $t('layout.0034') }}</div></div>
          </button>
        </div>

        <div class="rounded-xl border border-[#EAEAEF] bg-[#FAFAFB] divide-y divide-[#F1F1F2] overflow-hidden">
          
          <button class="w-full min-h-[46px] px-3.5 flex items-center gap-3 text-[14px] text-[#111113] active:bg-[#F4F4F5]" @click="openPanel('quota')">
            <Gauge class="w-[18px] h-[18px] text-[#52525B]" />{{ $t('agents.0112') }}</button>
          <button class="w-full min-h-[46px] px-3.5 flex items-center gap-3 text-[14px] text-[#111113] active:bg-[#F4F4F5]" @click="openPanel('fleet')">
            <Users class="w-[18px] h-[18px] text-[#52525B]" />{{ $t('agents.0114') }}</button>
          <button class="w-full min-h-[46px] px-3.5 flex items-center gap-3 text-[14px] text-[#111113] active:bg-[#F4F4F5]" @click="openPanel('invite')">
            <Gift class="w-[18px] h-[18px] text-[#52525B]" />{{ $t('agents.0113') }}</button>
          <button class="w-full min-h-[46px] px-3.5 flex items-center gap-3 text-[14px] text-[#111113] active:bg-[#F4F4F5]" @click="cycleTheme">
            <Moon v-if="theme === 'dark'" class="w-[18px] h-[18px] text-[#52525B]" />
            <Sun v-else-if="theme === 'light'" class="w-[18px] h-[18px] text-[#52525B]" />
            <Monitor v-else class="w-[18px] h-[18px] text-[#52525B]" />{{ $t('layout.0036') }}{{ themeLabel(theme) }}
          </button>
          <button class="w-full min-h-[46px] px-3.5 flex items-center gap-3 text-[14px] text-[#111113] active:bg-[#F4F4F5]" @click="toggleLocale">
            <Languages class="w-[18px] h-[18px] text-[#52525B]" />{{ $t('common.10307') }}
          </button>
          <button class="w-full min-h-[46px] px-3.5 flex items-center gap-3 text-[14px] text-[#111113] active:bg-[#F4F4F5]" @click="emit('close'); emit('openSettings')">
            <Settings class="w-[18px] h-[18px] text-[#52525B]" />{{ $t('agents.0119') }}</button>
        </div>

        <button class="w-full min-h-[46px] px-3.5 rounded-xl border border-[#FECACA] bg-white flex items-center justify-center gap-2 text-[14px] font-medium text-[#DC2626] active:bg-[#FEF2F2]" @click="requestLogout">
          <LogOut class="w-[18px] h-[18px]" />{{ $t('layout.0037') }}</button>
      </div>
    </section>
  </div>
  <AgentQuotaCenter :open="activePanel === 'quota'" @close="activePanel = ''" />
  <AgentInviteCenter :open="activePanel === 'invite'" @close="activePanel = ''" />
  <FleetProfileModal :open="activePanel === 'fleet'" :agents="agents" @close="activePanel = ''" @toast="emit('toast', $event)" />
  <FleetMemoryModal :open="activePanel === 'memory'" :agents="agents" @close="activePanel = ''" @toast="emit('toast', $event)" />
  <FleetGalleryModal :open="activePanel === 'gallery'" :agents="agents" @close="activePanel = ''" @toast="emit('toast', $event)" />
  <FleetEmailInboxModal :open="activePanel === 'email'" @close="activePanel = ''" @toast="emit('toast', $event)" />
  <FleetControlDrawer :open="activePanel === 'control'" :agents="agents" @close="activePanel = ''" @toast="emit('toast', $event)" />
</template>
