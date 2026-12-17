<script setup lang="ts">import { t as i18nText, useI18n } from '@/i18n'

import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import type { Component } from 'vue'
import { Plus, UserPlus, ListChecks, HeartPulse, Gauge, Gift, Settings, Radar, ShieldCheck, Sparkles, MessageSquare, Search, Hash, Languages } from 'lucide-vue-next'
import type { AgentOut, ChannelOut } from '@/types/muse'
import { useOverlayLayer } from './overlayLayer'

const props = defineProps<{ open: boolean; channels: ChannelOut[]; agents: AgentOut[]; listenGlobal?: boolean }>()
const { toggleLocale } = useI18n()
const rootRef = ref<HTMLElement | null>(null)
const listRef = ref<HTMLElement | null>(null)
// 手机上命令面板盖在「聊天详情」层之上：Escape/系统返回只关面板，不误退详情。
useOverlayLayer({
  isOpen: () => props.open,
  enabled: () => window.innerWidth < 1024,
  root: () => rootRef.value,
  dismiss: () => emit('close'),
})
const emit = defineEmits<{
  (e: 'close'): void
  (e: 'requestToggle'): void
  (e: 'selectChannel', channelId: number): void
  (e: 'openDm', agentId: number): void
  (e: 'openVm', agent: AgentOut): void
  (e: 'openSoul', agent: AgentOut): void
  (e: 'action', action: 'new-group' | 'add-agent' | 'dispatch-task' | 'fleet-check' | 'quota-center' | 'invite' | 'settings' | 'overview' | 'approvals' | 'roles'): void
}>()

type PaletteItem = { key: string; group: string; label: string; hint: string; icon: Component; agent?: AgentOut; run: () => void }
const query = ref('')
const cursor = ref(0)
const inputRef = ref<HTMLInputElement | null>(null)

const actions = computed<Array<{ key: string; label: string; hint: string; icon: Component; action: 'new-group' | 'add-agent' | 'dispatch-task' | 'fleet-check' | 'quota-center' | 'invite' | 'settings' | 'overview' | 'approvals' | 'roles' }>>(() => [
  { key: 'quick-language', label: i18nText("common.10307"), hint: i18nText("common.10303") + ' · English · Language', icon: Languages, action: 'settings' },
  { key: 'quick-new-group', label: i18nText("layout.0007"), hint: i18nText("layout.0008"), icon: Plus, action: 'new-group' },
  { key: 'quick-add-agent', label: i18nText("chat.0216"), hint: i18nText("layout.0008"), icon: UserPlus, action: 'add-agent' },
  { key: 'quick-dispatch', label: i18nText("layout.0009"), hint: i18nText("layout.0008"), icon: ListChecks, action: 'dispatch-task' },
  { key: 'quick-health', label: i18nText("layout.0010"), hint: i18nText("layout.0008"), icon: HeartPulse, action: 'fleet-check' },
  { key: 'quick-quota', label: i18nText("layout.0011"), hint: i18nText("layout.0008"), icon: Gauge, action: 'quota-center' },
  { key: 'quick-invite', label: i18nText("agents.0113"), hint: i18nText("layout.0008"), icon: Gift, action: 'invite' },
  { key: 'quick-settings', label: i18nText("agents.0119"), hint: i18nText("layout.0008"), icon: Settings, action: 'settings' },
  { key: 'quick-overview', label: i18nText("layout.0012"), hint: i18nText("layout.0013"), icon: Radar, action: 'overview' },
  { key: 'quick-approvals', label: i18nText("layout.0014"), hint: i18nText("layout.0013"), icon: ShieldCheck, action: 'approvals' },
])

function fuzzy(label: string, q: string): boolean {
  if (!q) return true
  const text = label.toLowerCase()
  let pos = 0
  for (const ch of q) {
    pos = text.indexOf(ch, pos)
    if (pos === -1) return false
    pos += 1
  }
  return true
}
const flat = computed<PaletteItem[]>(() => {
  const q = query.value.trim().toLowerCase()
  const out: PaletteItem[] = []
  for (const a of actions.value) {
    if (!fuzzy(a.label + a.hint, q)) continue
    out.push({ key: a.key, group: a.hint, label: a.label, hint: a.hint, icon: a.icon, run: () => { if (a.key === 'quick-language') toggleLocale(); else emit('action', a.action); emit('close') } })
  }
  for (const ch of props.channels) {
    if (!fuzzy(ch.name + i18nText("layout.0016"), q)) continue
    out.push({ key: 'channel-' + ch.id, group: i18nText("layout.0016"), label: ch.name, hint: i18nText("layout.0017"), icon: Hash, run: () => { emit('selectChannel', ch.id); emit('close') } })
  }
  for (const a of props.agents) {
    if (!fuzzy(a.display_name + a.handle + i18nText("layout.0018"), q)) continue
    out.push({
      key: 'agent-' + a.id, group: i18nText("layout.0019"), label: `@${a.handle} · ${a.display_name}`, hint: i18nText("layout.0020"), icon: MessageSquare, agent: a,
      run: () => { emit('openDm', a.id); emit('close') },
    })
  }
  return out
})
watch(flat, () => { cursor.value = 0 })
watch(cursor, async (value) => {
  await nextTick()
  listRef.value?.querySelector<HTMLElement>(`[data-index="${value}"]`)?.scrollIntoView({ block: 'nearest' })
})
watch(() => props.open, async (open) => {
  if (!open) return
  query.value = ''
  cursor.value = 0
  await nextTick()
  inputRef.value?.focus()
})
function move(delta: number) {
  if (!flat.value.length) return
  cursor.value = (cursor.value + delta + flat.value.length) % flat.value.length
}
function choose() {
  flat.value[cursor.value]?.run()
}
function quickAgent(agent: AgentOut, kind: 'vm' | 'soul') {
  if (kind === 'vm') emit('openVm', agent)
  else emit('openSoul', agent)
  emit('close')
}
function onGlobalKey(event: KeyboardEvent) {
  if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
    event.preventDefault()
    emit('requestToggle')
  }
}
onMounted(() => {
  if (props.listenGlobal !== false) window.addEventListener('keydown', onGlobalKey)
})
onUnmounted(() => window.removeEventListener('keydown', onGlobalKey))
</script>

<template>
  <div v-if="open" ref="rootRef" role="dialog" aria-modal="true" :aria-label="$t('common.3551')" class="fixed inset-0 z-[70] bg-black/40 backdrop-blur-[2px] flex items-start justify-center p-2.5 sm:pt-[10vh] animate-fade" @click.self="emit('close')">
    <div class="w-full max-w-[560px] rounded-2xl bg-white shadow-[0_24px_60px_rgba(0,0,0,0.18)] border border-[#EAEAEF] overflow-hidden animate-popover">
      <div class="h-[52px] px-4 flex items-center gap-2.5 border-b border-[#EAEAEF]">
        <Search class="w-4 h-4 text-[#8A8A93] shrink-0" />
        <input ref="inputRef" v-model="query" :placeholder="$t('layout.0069')" class="flex-1 min-w-0 bg-transparent outline-none text-[16px] sm:text-[14px] text-[#111113] placeholder:text-[#8A8A93]" @keydown.down.prevent="move(1)" @keydown.up.prevent="move(-1)" @keydown.enter.prevent="choose" @keydown.esc.prevent="emit('close')" />
        <kbd class="hidden sm:inline px-1.5 py-0.5 rounded border border-[#EAEAEF] bg-[#F7F7F8] text-[10px] text-[#8A8A93]">ESC</kbd>
      </div>
      <div ref="listRef" class="max-h-[min(460px,70dvh)] overflow-y-auto feishu-scroll p-2" role="listbox">
        <div v-if="!flat.length" class="py-10 text-center text-xs text-[#8A8A93]">
          <p>{{ $t('layout.0021') }}</p>
          <p class="mt-1 text-[11px] text-[#A1A1AA]">{{ $t('layout.0022') }}</p>
        </div>
        <template v-for="(item, idx) in flat" :key="item.key">
          <div v-if="idx === 0 || flat[idx - 1].group !== item.group" class="px-2 pt-2 pb-1 text-[10px] font-medium text-[#8A8A93]">{{ item.group }}</div>
          <div
            :data-index="idx"
            role="option"
            :aria-selected="cursor === idx"
            class="min-h-[44px] px-2.5 rounded-lg flex items-center gap-2.5 cursor-pointer"
            :class="cursor === idx ? 'bg-[#ECECEF]' : 'hover:bg-[#F7F7F8]'"
            @mouseenter="cursor = idx"
            @click="item.run()"
          >
            <component :is="item.icon" class="w-4 h-4 shrink-0" :class="cursor === idx ? 'text-[#111113]' : 'text-[#52525B]'" />
            <span class="min-w-0 flex-1 truncate text-[13px]" :class="cursor === idx ? 'text-[#111113] font-medium' : 'text-[#52525B]'">{{ item.label }}</span>
            <span v-if="item.agent?.transport === 'muse_direct'" class="flex items-center gap-1 shrink-0">
              <button class="min-h-10 min-w-10 sm:min-h-8 sm:min-w-8 px-2 rounded border border-[#EAEAEF] bg-white text-[10px] text-[#111113] hover:border-[#18181B] pressable" @click.stop="quickAgent(item.agent, 'vm')">{{ $t('agents.0070') }}</button>
              <button class="min-h-10 min-w-10 sm:min-h-8 sm:min-w-8 px-2 rounded border border-[#EAEAEF] bg-white text-[10px] text-[#111113] hover:border-[#18181B] pressable" @click.stop="quickAgent(item.agent, 'soul')">{{ $t('layout.0023') }}</button>
            </span>
            <span v-else class="text-[10px] text-[#8A8A93] shrink-0 hidden sm:inline">{{ item.hint }}</span>
          </div>
        </template>
      </div>
      <div class="h-8 px-3 border-t border-[#EAEAEF] bg-[#FAFAFB] flex items-center gap-3 text-[10px] text-[#8A8A93]"><span>{{ $t('layout.0024') }}</span><span>{{ $t('layout.0025') }}</span><span>{{ $t('layout.0026') }}</span></div>
    </div>
  </div>
</template>

