<script setup lang="ts">
import { MessageSquare, Bot, Sparkles, ShieldCheck, Radar, Search, VolumeX, Volume2, Settings, LogOut, Moon, Sun, Monitor, Languages } from 'lucide-vue-next'
import type { NavSection, RightDrawerTab } from '@/types/navigation'
import { themeLabel, useTheme } from '@/composables/useTheme'
import { useI18n } from '@/i18n'

const { theme, cycleTheme } = useTheme()
const { toggleLocale } = useI18n()

defineProps<{
  username: string
  activeNav: NavSection
  totalUnread: number
  pendingCount: number
  agentCount: number
  isMuted: boolean
  wsConnected: boolean
  activeRightTab: RightDrawerTab
  drawerOpen: boolean
}>()

defineEmits<{
  (e: 'selectNav', section: NavSection): void
  (e: 'openPalette'): void
  (e: 'openContext'): void
  (e: 'toggleMute'): void
  (e: 'openSettings'): void
  (e: 'logout'): void
}>()
</script>

<template>
  <aside class="hidden md:flex w-[62px] shrink-0 bg-[#F4F4F5] border-r border-[#E6E6EA] text-[#6E6E77] flex-col items-center justify-between py-3.5 select-none">
    <div class="flex flex-col items-center gap-3 w-full">
      <div class="relative cursor-pointer" :title="`${username} (Owner)`">
        <div class="w-9 h-9 rounded-xl bg-[#18181B] text-white font-semibold text-sm flex items-center justify-center shadow-[0_1px_2px_rgba(0,0,0,0.12)]">
          {{ username.slice(0, 1).toUpperCase() }}
        </div>
        <span class="absolute -bottom-0.5 -right-0.5 w-2.5 h-2.5 rounded-full ring-2 ring-[#F4F4F5] dark:ring-[#16171B]" :class="wsConnected ? 'bg-[#10B981]' : 'bg-[#F59E0B]'" />
      </div>
      <button class="w-9 h-9 rounded-xl hover:bg-black/[0.05] dark:hover:bg-white/[0.07] hover:text-[#111113] flex items-center justify-center pressable" :title="$t('common.3308')" @click="$emit('openPalette')" :aria-label="$t('common.3308')">
        <Search class="w-4 h-4" />
      </button>

      <nav class="flex flex-col items-center gap-1 w-full px-1.5 mt-0.5">
        <button
          class="w-full py-2 rounded-xl flex flex-col items-center gap-0.5 relative pressable whitespace-nowrap"
          :class="activeNav === 'chat' ? 'bg-white text-[#111113] font-medium shadow-[0_1px_2px_rgba(0,0,0,0.06),0_0_0_1px_rgba(0,0,0,0.05)]' : 'hover:bg-black/[0.04] dark:hover:bg-white/[0.06] hover:text-[#111113]'"
          :title="$t('common.3388')"
          @click="$emit('selectNav', 'chat')"
        >
          <MessageSquare class="w-[18px] h-[18px]" :stroke-width="activeNav === 'chat' ? 2 : 1.75" />
          <span class="text-[10px]">{{ $t('common.10401') }}</span>
          <span v-if="totalUnread > 0" class="absolute top-1 right-1 min-w-[15px] h-[15px] px-1 rounded-full bg-[#EF4444] text-white text-[9px] leading-[15px] text-center font-semibold">
            {{ totalUnread > 99 ? '99+' : totalUnread }}
          </span>
        </button>

        <button
          class="w-full py-2 rounded-xl flex flex-col items-center gap-0.5 relative pressable whitespace-nowrap"
          :class="activeNav === 'overview' ? 'bg-white text-[#111113] font-medium shadow-[0_1px_2px_rgba(0,0,0,0.06),0_0_0_1px_rgba(0,0,0,0.05)]' : 'hover:bg-black/[0.04] dark:hover:bg-white/[0.06] hover:text-[#111113]'"
          :title="$t('layout.0070')"
          @click="$emit('selectNav', 'overview')"
        >
          <Radar class="w-[18px] h-[18px]" :stroke-width="activeNav === 'overview' ? 2 : 1.75" />
          <span class="text-[10px]">{{ $t('layout.0001') }}</span>
        </button>

        <button
          class="w-full py-2 rounded-xl flex flex-col items-center gap-0.5 relative pressable whitespace-nowrap"
          :class="activeNav === 'agents' ? 'bg-white text-[#111113] font-medium shadow-[0_1px_2px_rgba(0,0,0,0.06),0_0_0_1px_rgba(0,0,0,0.05)]' : 'hover:bg-black/[0.04] dark:hover:bg-white/[0.06] hover:text-[#111113]'"
          :title="$t('layout.0071')"
          @click="$emit('selectNav', 'agents')"
        >
          <Bot class="w-[18px] h-[18px]" :stroke-width="activeNav === 'agents' ? 2 : 1.75" />
          <span class="text-[10px]">{{ $t('layout.0002') }}</span>
          <span v-if="agentCount > 0" class="absolute top-1 right-1 min-w-[15px] h-[15px] px-1 rounded-full bg-[#E4E4E8] dark:bg-white/15 text-[9px] leading-[15px] text-[#52525B] dark:text-white/80 font-medium text-center">{{ agentCount }}</span>
        </button>


        <button
          class="w-full py-2 rounded-xl flex flex-col items-center gap-0.5 relative pressable whitespace-nowrap"
          :class="activeNav === 'approvals' ? 'bg-white text-[#111113] font-medium shadow-[0_1px_2px_rgba(0,0,0,0.06),0_0_0_1px_rgba(0,0,0,0.05)]' : 'hover:bg-black/[0.04] dark:hover:bg-white/[0.06] hover:text-[#111113]'"
          :title="$t('common.3469')"
          @click="$emit('selectNav', 'approvals')"
        >
          <ShieldCheck class="w-[18px] h-[18px]" :stroke-width="activeNav === 'approvals' ? 2 : 1.75" />
          <span class="text-[10px]">{{ $t('layout.0003') }}</span>
          <span v-if="pendingCount > 0" class="absolute top-1 right-1 min-w-[15px] h-[15px] px-1 rounded-full bg-[#D97706] text-white text-[9px] leading-[15px] text-center font-semibold">
            {{ pendingCount }}
          </span>
        </button>
      </nav>
    </div>

    <div class="flex flex-col items-center gap-1.5">
      <button
        class="w-9 h-9 rounded-xl hover:bg-black/[0.05] dark:hover:bg-white/[0.07] hover:text-[#111113] flex items-center justify-center pressable"
        :title="$t('layout.0004', { 0: themeLabel(theme) })"
        @click="cycleTheme"
       :aria-label="$t('layout.0004', { 0: themeLabel(theme) })">
        <Moon v-if="theme === 'dark'" class="w-4 h-4" />
        <Sun v-else-if="theme === 'light'" class="w-4 h-4" />
        <Monitor v-else class="w-4 h-4" />
      </button>
      <button
        class="w-9 h-9 rounded-xl hover:bg-black/[0.05] dark:hover:bg-white/[0.07] flex items-center justify-center pressable"
        :class="isMuted ? 'text-[#EF4444] bg-[#FEECEB]' : 'hover:text-[#111113]'"
        :title="isMuted ? $t('layout.0005') : $t('layout.0006')"
        @click="$emit('toggleMute')"
       :aria-label="isMuted ? $t('layout.0005') : $t('layout.0006')">
        <VolumeX v-if="isMuted" class="w-4 h-4" /><Volume2 v-else class="w-4 h-4" />
      </button>
      <button class="w-9 h-9 rounded-xl hover:bg-black/[0.05] dark:hover:bg-white/[0.07] hover:text-[#111113] flex items-center justify-center pressable" :title="$t('layout.0073')" @click="$emit('openSettings')" :aria-label="$t('layout.0073')">
        <Settings class="w-4 h-4" />
      </button>
      <button class="w-9 h-9 rounded-xl hover:bg-black/[0.05] dark:hover:bg-white/[0.07] hover:text-[#111113] flex items-center justify-center pressable" :title="$t('common.10307')" @click="toggleLocale" :aria-label="$t('common.10307')">
        <Languages class="w-4 h-4" />
      </button>
      <button class="w-9 h-9 rounded-xl hover:bg-black/[0.05] dark:hover:bg-white/[0.07] hover:text-[#111113] flex items-center justify-center pressable" :title="$t('layout.0037')" @click="$emit('logout')" :aria-label="$t('layout.0037')">
        <LogOut class="w-4 h-4" />
      </button>
    </div>
  </aside>
</template>
