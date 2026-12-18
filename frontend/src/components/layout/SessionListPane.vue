<script setup lang="ts">import { t as i18nText } from '@/i18n'

import { computed, ref, watch } from 'vue'
import { Search, Plus, Users, KeyRound, Settings2, Bot, Command } from 'lucide-vue-next'
import type { AgentOut, ChannelOut } from '@/types/muse'
import { useScrollRestore } from '@/composables/useScrollRestore'
import { useClientPager } from '@/composables/useClientPager'
import ListPager from '@/components/shared/ListPager.vue'
import AgentAvatar from '@/components/shared/AgentAvatar.vue'
import SkeletonList from '@/components/shared/SkeletonList.vue'
import { agentStatusMeta } from '@/utils/chatComposer'
const props = defineProps<{
  channels: ChannelOut[]
  agents: AgentOut[]
  activeChannelId: number | null
  unreadByChannel: Record<number, number>
  lastPreviewByChannel: Record<number, string>
  onlineCount: number; loading?: boolean
}>()

const emit = defineEmits<{
  (e: 'selectChannel', id: number): void
  (e: 'openDm', agentId: number): void
  (e: 'openCreateChannel'): void
  (e: 'openAddAgent'): void
  (e: 'editCredentials', agent: AgentOut): void
  (e: 'openPalette'): void
}>()

const search = ref('')
const filterTab = ref<'all' | 'group' | 'dm'>('all')
const showPlusMenu = ref(false)
const unreadOnly = ref(false)
const activityRank = ref<Record<number, number>>({})
const previewSnapshot: Record<number, string> = {}
const unreadSnapshot: Record<number, number> = {}
let activitySeq = 0
const listRef = ref<HTMLElement | null>(null)
const { save: saveListScroll } = useScrollRestore(listRef)

watch(
  () => props.lastPreviewByChannel,
  (map) => {
    for (const [key, text] of Object.entries(map)) {
      const id = Number(key)
      if (previewSnapshot[id] === text) continue
      previewSnapshot[id] = text
      if (id !== props.activeChannelId) activityRank.value[id] = ++activitySeq
    }
  },
  { deep: true, immediate: true },
)

watch(
  () => props.unreadByChannel,
  (map) => {
    for (const [key, count] of Object.entries(map)) {
      const id = Number(key)
      const grown = count > (unreadSnapshot[id] || 0)
      if (grown && id !== props.activeChannelId) activityRank.value[id] = ++activitySeq
      unreadSnapshot[id] = count
    }
  },
  { deep: true, immediate: true },
)

const dmChannelByAgent = computed(() => {
  const map = new Map<number, ChannelOut>()
  for (const ch of props.channels) {
    if (ch.channel_type === 'dm' && ch.dm_agent_id) map.set(ch.dm_agent_id, ch)
  }
  return map
})

const groupChannels = computed(() => {
  const q = search.value.trim().toLowerCase()
  return props.channels
    .filter(
      (c) =>
        c.channel_type === 'group' &&
        (!unreadOnly.value || (props.unreadByChannel[c.id] || 0) > 0) &&
        (!q || c.name.toLowerCase().includes(q) || c.slug.toLowerCase().includes(q)),
    )
    .sort((a, b) => (activityRank.value[b.id] || 0) - (activityRank.value[a.id] || 0))
})

const filteredAgents = computed(() => {
  const q = search.value.trim().toLowerCase()
  return props.agents
    .filter((a) => {
      const dm = dmChannelByAgent.value.get(a.id)
      if (unreadOnly.value && (!dm || (props.unreadByChannel[dm.id] || 0) === 0)) return false
      return (
        !q ||
        a.handle.toLowerCase().includes(q) ||
        a.display_name.toLowerCase().includes(q) ||
        a.role.toLowerCase().includes(q)
      )
    })
    .sort((a, b) => {
      const da = dmChannelByAgent.value.get(a.id)
      const db = dmChannelByAgent.value.get(b.id)
      return (db ? activityRank.value[db.id] || 0 : 0) - (da ? activityRank.value[da.id] || 0 : 0)
    })
})
const groupPager = useClientPager(groupChannels, 12), agentPager = useClientPager(filteredAgents, 12)
watch([search, filterTab, unreadOnly], () => { groupPager.reset(); agentPager.reset() })

function statusDotClass(status: AgentOut['status']): string {
  if (status === 'working' || status === 'thinking' || status === 'discussing') return 'bg-[#2563EB] breathe'
  if (status === 'waiting_human') return 'bg-[#F59E0B] breathe'
  if (status === 'auth_expired') return 'bg-[#EF4444] breathe'
  if (status === 'idle') return 'bg-[#10B981]'
  return 'bg-[#D4D4D8]'
}

function alertTag(a: AgentOut): string {
  if (a.status === 'auth_expired') return i18nText("layout.0042")
  if (a.status === 'pending_handshake') return i18nText("layout.0043")
  if (a.transport === 'muse_direct' && a.approval_policy === 'yolo') return 'YOLO'
  return ''
}

function statusLabel(a: AgentOut): string {
  if (a.status === 'offline') return i18nText("agents.0056")
  if (a.status === 'auth_expired') return i18nText("layout.0044")
  if (a.status === 'pending_handshake') return i18nText("layout.0045")
  if (a.status === 'idle') return i18nText("layout.0046")
  return agentStatusMeta(a.status).label
}

function agentPreview(a: AgentOut): string {
  if (a.status === 'auth_expired') return i18nText("layout.0047")
  if (a.status === 'pending_handshake') return i18nText("layout.0048")
  if (a.current_step) return a.progress > 0 && a.status === 'working' ? `[${a.progress}%] ${a.current_step}` : a.current_step
  const dm = dmChannelByAgent.value.get(a.id)
  if (dm && props.lastPreviewByChannel[dm.id]) return props.lastPreviewByChannel[dm.id]
  return a.status === 'idle' ? i18nText("agents.0057") : agentStatusMeta(a.status).label
}

function avatarTone(seed: number): string {
  const palette = [
    'bg-[#ECEEF2] text-[#27272A] dark:bg-[#24262E] dark:text-[#E4E4E7]',
    'bg-[#EBF2EE] text-[#1F4A37] dark:bg-[#1C2A24] dark:text-[#A7F3D0]',
    'bg-[#F3EFE9] text-[#614223] dark:bg-[#2B241C] dark:text-[#FDE68A]',
    'bg-[#EFECF6] text-[#433075] dark:bg-[#252033] dark:text-[#DDD6FE]',
    'bg-[#EAF0F6] text-[#1D3E63] dark:bg-[#1C2533] dark:text-[#BFDBFE]',
  ]
  return palette[seed % palette.length]
}
</script>

<template>
  <section class="w-full md:w-[272px] shrink-0 bg-[#F7F7F8] border-r border-[#E8E8EC] flex flex-col select-none h-full">
    <div class="h-[56px] px-3 flex items-center gap-2 shrink-0">
      <div class="flex-1 h-9 sm:h-8 px-2.5 rounded-xl bg-[#ECECEF] border border-transparent flex items-center gap-2 text-[#8A8A93] transition-[background-color,border-color,box-shadow] focus-within:bg-white focus-within:border-[#D4D4DC] focus-within:shadow-[0_1px_2px_rgba(0,0,0,0.04)]">
        <Search class="w-3.5 h-3.5 shrink-0" />
        <input
          v-model="search"
          type="text"
          :placeholder="$t('common.3976')"
          class="bg-transparent w-full text-[16px] sm:text-xs text-[#111113] placeholder:text-[#8A8A93] focus:outline-none"
        />
      </div>
      <button
        :title="$t('common.3308')"
        class="md:hidden w-9 h-9 rounded-xl bg-[#ECECEF] pressable hover:bg-[#E2E2E6] text-[#52525B] flex items-center justify-center shrink-0"
        @click="emit('openPalette')"
       :aria-label="$t('common.3308')">
        <Command class="w-4 h-4" />
      </button>
      <div class="relative shrink-0">
        <button
          :title="$t('layout.0074')"
          class="w-9 h-9 sm:w-8 sm:h-8 rounded-xl bg-[#ECECEF] pressable hover:bg-[#E2E2E6] text-[#52525B] hover:text-[#111113] flex items-center justify-center"
          @click="showPlusMenu = !showPlusMenu"
         :aria-label="$t('layout.0074')">
          <Plus class="w-4 h-4" />
        </button>
        <div v-if="showPlusMenu" class="fixed inset-0 z-20" @click="showPlusMenu = false" />
        <div v-if="showPlusMenu" class="absolute right-0 top-10 w-44 rounded-xl bg-white/95 backdrop-blur border border-[#E4E4E8] shadow-[0_10px_30px_rgba(0,0,0,0.08)] p-1 z-30 text-xs animate-popover">
          <button class="w-full min-h-[38px] sm:min-h-0 px-2.5 py-2 rounded-lg pressable hover:bg-[#F4F4F5] flex items-center gap-2 text-left text-[#111113]" @click="showPlusMenu = false; emit('openCreateChannel')">
            <Users class="w-3.5 h-3.5 text-[#52525B]" />{{ $t('layout.0007') }}</button>
          <button class="w-full min-h-[38px] sm:min-h-0 px-2.5 py-2 rounded-lg pressable hover:bg-[#F4F4F5] flex items-center gap-2 text-left text-[#111113]" @click="showPlusMenu = false; emit('openAddAgent')">
            <Bot class="w-3.5 h-3.5 text-[#52525B]" />{{ $t('agents.0120') }}</button>
        </div>
      </div>
    </div>

    <div class="px-3 pb-2 flex items-center gap-1 border-b border-[#ECECEF] text-xs text-[#6E6E77] shrink-0 whitespace-nowrap">
      <div class="inline-flex items-center p-0.5 rounded-lg bg-[#ECECEF]">
        <button type="button" class="px-2.5 py-1 rounded-md text-[11px] pressable transition-colors" :aria-pressed="filterTab === 'all'" :class="filterTab === 'all' ? 'bg-white text-[#111113] font-medium shadow-[0_1px_2px_rgba(0,0,0,0.06)]' : 'hover:text-[#111113]'" @click="filterTab = 'all'">{{ $t('agents.0104') }}</button>
        <button type="button" class="px-2.5 py-1 rounded-md text-[11px] pressable transition-colors" :aria-pressed="filterTab === 'group'" :class="filterTab === 'group' ? 'bg-white text-[#111113] font-medium shadow-[0_1px_2px_rgba(0,0,0,0.06)]' : 'hover:text-[#111113]'" @click="filterTab = 'group'">{{ $t('layout.0049') }}</button>
        <button type="button" class="px-2.5 py-1 rounded-md text-[11px] pressable transition-colors" :aria-pressed="filterTab === 'dm'" :class="filterTab === 'dm' ? 'bg-white text-[#111113] font-medium shadow-[0_1px_2px_rgba(0,0,0,0.06)]' : 'hover:text-[#111113]'" @click="filterTab = 'dm'">{{ $t('layout.0050') }}</button>
      </div>
      <button
        class="ml-auto h-7 px-2 rounded-lg text-[11px] shrink-0 pressable inline-flex items-center gap-1 transition-colors"
        :class="unreadOnly ? 'bg-[#18181B] text-white font-medium' : 'text-[#8A8A93] hover:bg-black/[0.04] hover:text-[#111113]'"
        :aria-pressed="unreadOnly"
        @click="unreadOnly = !unreadOnly"
      >{{ $t('layout.0051') }}</button>
      <span class="text-[11px] text-[#8A8A93] tabular-nums shrink-0 pl-0.5" :title="$t('common.4064')">
        <b class="font-medium text-[#10B981]">{{ onlineCount }}</b>/{{ agents.length }}
      </span>
    </div>

    <div ref="listRef" class="flex-1 overflow-y-auto feishu-scroll px-2 py-2 space-y-0.5">
      <SkeletonList v-if="loading" :rows="9" />
      <template v-else>
      <template v-if="filterTab === 'all' || filterTab === 'group'">
        <button
          v-for="ch in groupPager.items.value"
          :key="`g-${ch.id}`"
          class="relative w-full text-left px-2.5 py-2 rounded-xl flex items-center gap-2.5 pressable transition-[background-color,box-shadow]"
          :class="activeChannelId === ch.id ? 'bg-white shadow-[0_1px_2px_rgba(0,0,0,0.05),0_0_0_1px_rgba(0,0,0,0.06)]' : 'hover:bg-black/[0.035] dark:hover:bg-white/[0.04]'"
          @click="saveListScroll(); emit('selectChannel', ch.id)"
        >
          <div class="w-9 h-9 rounded-xl text-[12px] font-semibold flex items-center justify-center shrink-0 ring-1 ring-black/[0.05]" :class="avatarTone(ch.id)">
            {{ ch.name.replace(/^#/, '').slice(0, 1).toUpperCase() }}
          </div>
          <div class="min-w-0 flex-1">
            <div class="flex items-center justify-between gap-1.5 whitespace-nowrap">
              <span class="text-[13px] font-medium text-[#111113] truncate">{{ ch.name }}</span>
              <span v-if="ch.is_muted" class="text-[10px] text-[#EF4444] shrink-0">{{ $t('layout.0052') }}</span>
              <span v-else class="text-[10px] text-[#8A8A93] tabular-nums shrink-0">{{ ch.members.length }}{{ $t('agents.0158') }}</span>
            </div>
            <div class="flex items-center justify-between gap-1.5 mt-0.5">
              <span class="text-[11.5px] text-[#8A8A93] truncate">{{ lastPreviewByChannel[ch.id] || ch.topic || $t('layout.0053') }}</span>
              <span
                v-if="(unreadByChannel[ch.id] || 0) > 0"
                class="min-w-[16px] h-4 px-1 rounded-full bg-[#EF4444] text-white text-[10px] leading-4 text-center font-medium shrink-0"
              >
                {{ unreadByChannel[ch.id] }}
              </span>
            </div>
          </div>
        </button>
      </template>
      <ListPager :page="groupPager.page.value" :pages="groupPager.pages.value" @prev="groupPager.prev()" @next="groupPager.next()" />

      <template v-if="filterTab === 'all' || filterTab === 'dm'">
        <div
          v-for="a in agentPager.items.value"
          :key="`a-${a.id}`"
          class="relative w-full text-left px-2.5 py-2 rounded-xl flex items-center gap-2.5 pressable cursor-pointer group transition-[background-color,box-shadow]"
          :class="dmChannelByAgent.get(a.id)?.id === activeChannelId ? 'bg-white shadow-[0_1px_2px_rgba(0,0,0,0.05),0_0_0_1px_rgba(0,0,0,0.06)]' : 'hover:bg-black/[0.035] dark:hover:bg-white/[0.04]'"
          @click="saveListScroll(); emit('openDm', a.id)"
        >
          <div class="relative shrink-0">
            <AgentAvatar :agent-id="a.id" :name="a.handle" :tone-class="a.status === 'pending_handshake' ? 'bg-[#E4E4E8] text-[#71717A]' : avatarTone(a.id + 2)" :agent-status="a.status" :agent-step="a.current_step" :agent-progress="a.progress" :custom-avatar-url="a.custom_avatar_url" class="w-9 h-9 rounded-full text-[11px] font-semibold ring-1 ring-black/[0.05]" />
            <span class="absolute bottom-0 right-0 w-2.5 h-2.5 rounded-full ring-2 ring-[#F7F7F8] dark:ring-[#16171B]" :class="statusDotClass(a.status)" :title="statusLabel(a)" />
          </div>
          <div class="min-w-0 flex-1">
            <div class="flex items-center justify-between gap-1 whitespace-nowrap">
              <div class="flex items-center gap-1.5 min-w-0">
                <span class="text-[13px] font-medium text-[#111113] truncate">{{ a.display_name }}</span>
                <span
                  v-if="alertTag(a)"
                  class="px-1.5 py-px rounded text-[10px] font-medium shrink-0"
                  :class="a.status === 'auth_expired' ? 'bg-[#FEECEB] text-[#DC2626]' : 'bg-[#ECECEF] text-[#52525B]'"
                >
                  {{ alertTag(a) }}
                </span>
              </div>
              <button
                :title="a.status === 'auth_expired' ? $t('layout.0054') : $t('layout.0055')"
                class="w-7 h-7 rounded-lg pressable hover:bg-black/[0.06] shrink-0 flex items-center justify-center transition-opacity"
                :class="a.status === 'auth_expired' ? 'text-[#EF4444] opacity-100' : 'text-[#8A8A93] hover:text-[#111113] sm:opacity-0 sm:group-hover:opacity-100 sm:focus:opacity-100'"
                @click.stop="emit('editCredentials', a)"
               :aria-label="a.status === 'auth_expired' ? $t('layout.0054') : $t('layout.0055')">
                <KeyRound v-if="a.status === 'auth_expired'" class="w-3.5 h-3.5" />
                <Settings2 v-else class="w-3.5 h-3.5" />
              </button>
            </div>
            <div class="flex items-center justify-between gap-1.5 mt-0.5">
              <span class="text-[11.5px] text-[#8A8A93] truncate">{{ agentPreview(a) }}</span>
              <span
                v-if="dmChannelByAgent.get(a.id) && (unreadByChannel[dmChannelByAgent.get(a.id)!.id] || 0) > 0"
                class="min-w-[16px] h-4 px-1 rounded-full bg-[#EF4444] text-white text-[10px] leading-4 text-center font-medium shrink-0"
              >
                {{ unreadByChannel[dmChannelByAgent.get(a.id)!.id] }}
              </span>
            </div>
          </div>
        </div>
      </template>
      <ListPager :page="agentPager.page.value" :pages="agentPager.pages.value" @prev="agentPager.prev()" @next="agentPager.next()" />
      </template>
    </div>
  </section>
</template>
