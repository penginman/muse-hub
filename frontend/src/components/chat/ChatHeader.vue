<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ArrowLeft, MoreHorizontal, Monitor, PanelRight, Search, UserPlus } from 'lucide-vue-next'
import ChatHeaderMenu from '@/components/chat/ChatHeaderMenu.vue'
import AdminMentionsButton from '@/components/chat/AdminMentionsButton.vue'
import type { ChannelOut } from '@/types/muse'

const props = defineProps<{
  channel: ChannelOut | null
  hasDirectAgent: boolean
  searchOpen: boolean
  onlineMemberCount?: number
  mentionRefreshKey?: number
}>()

const emit = defineEmits<{
  (e: 'backToList'): void
  (e: 'toggleMobileNav'): void
  (e: 'toggleSearch'): void
  (e: 'openVmScreen'): void
  (e: 'openAddMember'): void
  (e: 'toggleMute'): void
  (e: 'clearChannel'): void
  (e: 'deleteChannel'): void
  (e: 'toggleDrawer'): void
  (e: 'jumpMessage', msgId: number): void
}>()

const menuOpen = ref(false)
watch(() => props.channel?.id, () => { menuOpen.value = false })
const showOnlineCount = computed(() => props.channel?.channel_type === 'group' && props.onlineMemberCount !== undefined)
const onlineCount = computed(() => Math.max(0, Math.min(props.onlineMemberCount ?? 0, props.channel?.members.length ?? 0)))
</script>

<template>
  <header class="relative z-20 h-[56px] px-2.5 sm:px-5 border-b border-[#ECECEF] bg-white/90 backdrop-blur-md flex items-center justify-between gap-2 shrink-0">
    <div class="flex items-center gap-2.5 min-w-0 flex-1">
      <button
        type="button"
        :title="$t('common.1423')"
        :aria-label="$t('common.1423')"
        class="md:hidden w-10 h-10 rounded-xl pressable text-[#52525B] hover:bg-[#F4F4F5] flex items-center justify-center shrink-0"
        @click="emit('backToList')"
      >
        <ArrowLeft class="w-5 h-5" />
      </button>

      <template v-if="channel">
        <div
          class="w-8 h-8 text-[11px] font-semibold flex items-center justify-center shrink-0 ring-1 ring-black/[0.06]"
          :class="channel.channel_type === 'group' ? 'rounded-xl bg-[#ECEEF2] text-[#27272A]' : 'rounded-full bg-[#EBF2EE] text-[#1F4A37]'"
        >
          {{ channel.name.replace(/^[@#]/, '').slice(0, 2).toUpperCase() }}
        </div>
        <div class="min-w-0 flex-1">
          <div class="flex items-center gap-2 min-w-0 whitespace-nowrap">
            <h1 class="text-[14.5px] font-semibold text-[#111113] tracking-[-0.01em] truncate">{{ channel.name }}</h1>
            <span v-if="!showOnlineCount" class="hidden sm:inline text-[11px] text-[#8A8A93] shrink-0">
              {{ channel.channel_type === 'group' ? $t('chat.0130', { 0: channel.members.length }) : $t('agents.0068') }}
            </span>
            <span v-if="showOnlineCount" class="hidden sm:inline-flex items-center gap-1 text-[11px] shrink-0" :class="onlineCount === 0 ? 'text-[#B42318]' : 'text-[#8A8A93]'">
              <span v-if="onlineCount > 0" class="w-1.5 h-1.5 rounded-full bg-[#10B981]" />
              {{ onlineCount }}/{{ channel.members.length }} {{ $t('agents.0089') }}</span>
            <button
              v-if="channel.is_muted"
              type="button"
              :title="$t('common.1474')"
              class="px-1.5 py-0.5 rounded-md text-[10px] bg-[#FEECEB] text-[#DC2626] font-medium shrink-0 pressable"
              @click="emit('toggleMute')"
            >{{ $t('chat.0131') }}</button>
          </div>
          <p class="hidden sm:flex text-[11px] text-[#8A8A93] truncate items-center gap-1.5 leading-4">
            <button
              v-if="channel.channel_type === 'group'"
              type="button"
              :title="$t('common.1526')"
              class="hover:text-[#111113] transition-colors shrink-0"
              @click="emit('openAddMember')"
            >{{ $t('chat.0132') }}{{ channel.max_hops }}{{ $t('agents.0160') }}</button>
            <span v-if="channel.channel_type === 'group'" class="text-[#D4D4D8]">·</span>
            <span class="truncate">{{ channel.channel_type === 'group' ? (channel.topic || $t('chat.0133')) : $t('chat.0134') }}</span>
          </p>
        </div>
      </template>
    </div>

    <div class="relative flex items-center gap-0.5 sm:gap-1 text-[#6E6E77] shrink-0 whitespace-nowrap">
      <AdminMentionsButton v-if="channel" :channel-id="channel.id" :refresh-key="mentionRefreshKey" @jump-message="emit('jumpMessage', $event)" />
      <button
        v-if="hasDirectAgent"
        type="button"
        :title="$t('chat.0242')"
        class="w-10 h-10 sm:w-auto sm:h-8 sm:px-2.5 rounded-xl pressable bg-[#F4F4F5] hover:bg-[#EAEAEF] text-[#111113] text-xs font-medium flex items-center justify-center sm:gap-1.5"
        @click="emit('openVmScreen')"
      >
        <Monitor class="w-3.5 h-3.5 shrink-0" /><span class="hidden xl:inline">{{ $t('agents.0070') }}</span>
      </button>
      <button
        v-if="channel"
        type="button"
        :title="$t('common.1579')"
        class="hidden sm:flex w-8 h-8 rounded-xl pressable items-center justify-center"
        :class="searchOpen ? 'bg-[#ECECEF] text-[#111113]' : 'hover:bg-[#F4F4F5] hover:text-[#111113]'"
        @click="emit('toggleSearch')"
       :aria-label="$t('common.1579')">
        <Search class="w-4 h-4" />
      </button>
      <button
        v-if="channel?.channel_type === 'group'"
        type="button"
        :title="$t('common.1633')"
        class="hidden sm:flex h-8 px-2.5 rounded-xl pressable text-xs items-center gap-1 bg-[#F4F4F5] hover:bg-[#EAEAEF] text-[#111113]"
        @click="emit('openAddMember')"
      >
        <UserPlus class="w-4 h-4 shrink-0" /><span>{{ $t('chat.0135') }}{{ channel.members.length ? ` ${channel.members.length}` : '' }}</span>
      </button>
      <button
        type="button"
        :title="$t('common.1688')"
        class="w-10 h-10 sm:w-8 sm:h-8 rounded-xl pressable hover:bg-[#F4F4F5] hover:text-[#111113] flex items-center justify-center"
        @click="emit('toggleDrawer')"
       :aria-label="$t('common.1688')">
        <PanelRight class="w-4 h-4" />
      </button>
      <button
        type="button"
        :title="$t('common.1744')"
        class="w-10 h-10 sm:w-8 sm:h-8 rounded-xl pressable flex items-center justify-center"
        :class="menuOpen ? 'bg-[#ECECEF] text-[#111113]' : 'hover:bg-[#F4F4F5] hover:text-[#111113]'"
        @click="menuOpen = !menuOpen"
       :aria-label="$t('common.1744')">
        <MoreHorizontal class="w-4 h-4" />
      </button>
      <div v-if="menuOpen" class="fixed inset-0 z-40" @click="menuOpen = false" />
      <ChatHeaderMenu
        :open="menuOpen"
        :channel="channel"
        @close="menuOpen = false"
        @toggle-search="emit('toggleSearch')"
        @open-add-member="emit('openAddMember')"
        @toggle-mute="emit('toggleMute')"
        @clear-channel="emit('clearChannel')"
        @delete-channel="emit('deleteChannel')"
      />
    </div>
  </header>
</template>
