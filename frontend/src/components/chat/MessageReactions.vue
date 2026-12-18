<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { SmilePlus } from 'lucide-vue-next'
import { channelApi } from '@/api/channels'
import { t as i18nText } from '@/i18n'
import { groupReactions, normalizeReactions } from '@/utils/reactions'
import type { AgentOut, MessageOut, MessageReaction } from '@/types/muse'

const props = defineProps<{ msg: MessageOut; agents?: AgentOut[] }>()

const PICKER_EMOJIS = ['👍', '❤️', '😂', '🎉', '👀', '✅', '🙏', '🔥', '💡', '🤔', '👏', '🚀', '😅', '🫡', '💯', '⭐']

const reactions = ref<MessageReaction[]>([])
const pickerOpen = ref(false)
const reactingEmoji = ref('')
const reactError = ref('')
const rootRef = ref<HTMLElement | null>(null)
let reactSeq = 0

watch(
  () => [props.msg.id, props.msg.meta?.reactions] as const,
  ([id, saved], prev) => {
    reactions.value = normalizeReactions(saved)
    if (prev && prev[0] !== id) {
      reactSeq += 1
      reactingEmoji.value = ''
      reactError.value = ''
      pickerOpen.value = false
    }
  },
  { immediate: true },
)

const groups = computed(() => groupReactions(reactions.value))
const agentById = computed(() => new Map((props.agents ?? []).map((agent) => [agent.id, agent])))

function sourceLabel(reaction: MessageReaction): string {
  if (reaction.by === 'admin') return 'admin'
  const agent = reaction.agent_id ? agentById.value.get(reaction.agent_id) : undefined
  if (agent) return agent.display_name || agent.handle
  return reaction.by || ''
}

function groupSources(emoji: string): string {
  const group = groups.value.find((item) => item.emoji === emoji)
  if (!group) return ''
  return [...new Set(group.reactions.map(sourceLabel).filter(Boolean))].join('、')
}

function applyReactions(next: MessageReaction[]): void {
  reactions.value = next
  if (props.msg.meta) props.msg.meta.reactions = [...next]
  else props.msg.meta = { reactions: [...next] }
}

async function react(emoji: string): Promise<void> {
  if (reactingEmoji.value || !props.msg.channel_id || !props.msg.id) return
  const seq = ++reactSeq
  reactingEmoji.value = emoji
  reactError.value = ''
  pickerOpen.value = false
  try {
    const res = await channelApi.toggleReaction(props.msg.channel_id, props.msg.id, emoji)
    if (seq !== reactSeq) return
    const returned = (res as MessageOut)?.meta?.reactions
      ?? (res as { reactions?: Array<string | MessageReaction> })?.reactions
    if (Array.isArray(returned)) {
      applyReactions(normalizeReactions(returned))
    } else if (reactions.value.some((item) => item.emoji === emoji && item.by === 'admin')) {
      applyReactions(reactions.value.filter((item) => !(item.emoji === emoji && item.by === 'admin')))
    } else {
      applyReactions([...reactions.value, { emoji, by: 'admin', agent_id: null }])
    }
  } catch (error) {
    if (seq === reactSeq) reactError.value = error instanceof Error ? error.message : i18nText('chat.0196')
  } finally {
    if (seq === reactSeq) reactingEmoji.value = ''
  }
}

function onDocPointerDown(event: PointerEvent): void {
  if (!pickerOpen.value) return
  const target = event.target as Node | null
  if (target && rootRef.value?.contains(target)) return
  pickerOpen.value = false
}

function onDocKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape') pickerOpen.value = false
}

onMounted(() => {
  document.addEventListener('pointerdown', onDocPointerDown)
  document.addEventListener('keydown', onDocKeydown)
})
onUnmounted(() => {
  document.removeEventListener('pointerdown', onDocPointerDown)
  document.removeEventListener('keydown', onDocKeydown)
})
</script>

<template>
  <span ref="rootRef" class="relative inline-flex flex-wrap items-center gap-1">
    <button
      v-for="group in groups"
      :key="group.emoji"
      type="button"
      :disabled="Boolean(reactingEmoji)"
      :aria-pressed="group.byAdmin"
      :title="groupSources(group.emoji) ? $t('chat.0249', { 0: groupSources(group.emoji), 1: group.emoji }) : group.emoji"
      :aria-label="group.byAdmin ? $t('chat.0250', { 0: group.emoji }) : $t('chat.0209', { 0: group.emoji })"
      class="inline-flex h-7 max-w-[180px] items-center gap-1 rounded-full border px-1.5 text-[12px] leading-none transition pressable disabled:opacity-50"
      :class="group.byAdmin
        ? 'border-[#18181B]/25 bg-[#F1F1F3] text-[#111113] dark:border-white/25 dark:bg-white/10'
        : 'border-[#E4E4E8] bg-white text-[#52525B] hover:bg-[#F1F1F3] dark:hover:bg-white/10'"
      @click="react(group.emoji)"
    >
      <span>{{ group.emoji }}</span>
      <span v-if="groupSources(group.emoji)" class="truncate text-[10px] text-[#8A8A93]">{{ groupSources(group.emoji) }}</span>
      <span v-else-if="group.reactions.length > 1" class="text-[10px] text-[#8A8A93]">{{ group.reactions.length }}</span>
    </button>

    <button
      type="button"
      class="inline-flex h-7 w-7 items-center justify-center rounded-full border border-transparent text-[#8A8A93] transition pressable hover:bg-[#F1F1F3] hover:text-[#111113] dark:hover:bg-white/10"
      :aria-expanded="pickerOpen"
      :aria-label="$t('chat.0248')"
      :title="$t('chat.0248')"
      @click="pickerOpen = !pickerOpen"
    >
      <SmilePlus class="h-4 w-4" />
    </button>

    <span
      v-if="pickerOpen"
      class="absolute bottom-full z-20 mb-1 grid w-[216px] grid-cols-8 gap-0.5 rounded-2xl border border-[#E4E4E8] bg-white p-1.5 shadow-lg"
      :class="msg.sender_type === 'human' ? 'right-0' : 'left-0'"
      role="menu"
      :aria-label="$t('chat.0248')"
    >
      <button
        v-for="emoji in PICKER_EMOJIS"
        :key="emoji"
        type="button"
        role="menuitem"
        :disabled="Boolean(reactingEmoji)"
        :aria-label="$t('chat.0209', { 0: emoji })"
        class="flex h-8 w-6 items-center justify-center rounded-lg text-[15px] leading-none transition pressable hover:bg-[#F1F1F3] dark:hover:bg-white/10 disabled:opacity-50"
        @click="react(emoji)"
      >{{ emoji }}</button>
    </span>

    <span v-if="reactError" class="text-[11px] text-[#DC2626]">{{ reactError }}</span>
  </span>
</template>
