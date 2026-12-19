<script setup lang="ts">
import { onMounted, onUnmounted, ref, watch } from 'vue'
import { AtSign } from 'lucide-vue-next'
import { mentionApi, type AdminMentionItem } from '@/api/mentions'
import { formatChatTime } from '@/utils/chatTime'

const props = defineProps<{ channelId: number | null; refreshKey?: number }>()
const emit = defineEmits<{ (e: 'jumpMessage', msgId: number): void }>()

const available = ref(false)
const items = ref<AdminMentionItem[]>([])
const unreadCount = ref(0)
const open = ref(false)
const rootRef = ref<HTMLElement | null>(null)
let loadSeq = 0

async function load(): Promise<void> {
  if (!props.channelId) {
    available.value = false
    items.value = []
    unreadCount.value = 0
    return
  }
  const seq = ++loadSeq
  try {
    const result = await mentionApi.listMine(props.channelId)
    if (seq !== loadSeq) return
    available.value = true
    items.value = result.items
    unreadCount.value = result.unreadCount
  } catch {
    // Backend not ready yet: hide the entry instead of breaking the header.
    if (seq === loadSeq) available.value = false
  }
}

watch(() => props.channelId, () => { open.value = false; void load() }, { immediate: true })
let refreshTimer: number | null = null
watch(() => props.refreshKey, () => {
  // New messages can arrive in bursts; coalesce badge refreshes.
  if (refreshTimer !== null) window.clearTimeout(refreshTimer)
  refreshTimer = window.setTimeout(() => { refreshTimer = null; void load() }, 700)
})

async function toggle(): Promise<void> {
  open.value = !open.value
  if (open.value) await load()
}

const markingAll = ref(false)
async function markAllRead(): Promise<void> {
  if (!props.channelId || markingAll.value || unreadCount.value === 0) return
  markingAll.value = true
  const previousUnread = unreadCount.value
  const previousRead = items.value.map((item) => item.read)
  unreadCount.value = 0
  for (const item of items.value) item.read = true
  try {
    await mentionApi.markAllRead(props.channelId)
  } catch {
    unreadCount.value = previousUnread
    items.value.forEach((item, index) => { item.read = previousRead[index] })
  } finally {
    markingAll.value = false
  }
}

async function pick(item: AdminMentionItem): Promise<void> {
  open.value = false
  emit('jumpMessage', item.messageId)
  if (!props.channelId || item.read) return
  item.read = true
  unreadCount.value = Math.max(0, unreadCount.value - 1)
  try {
    await mentionApi.markRead(props.channelId, item.messageId)
  } catch {
    // Jump already happened; a failed read-mark just leaves the badge stale.
  }
}

function onDocPointerDown(event: PointerEvent): void {
  if (!open.value) return
  const target = event.target as Node | null
  if (target && rootRef.value?.contains(target)) return
  open.value = false
}
function onDocKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape') open.value = false
}
onMounted(() => {
  document.addEventListener('pointerdown', onDocPointerDown)
  document.addEventListener('keydown', onDocKeydown)
})
onUnmounted(() => {
  if (refreshTimer !== null) window.clearTimeout(refreshTimer)
  document.removeEventListener('pointerdown', onDocPointerDown)
  document.removeEventListener('keydown', onDocKeydown)
})
</script>

<template>
  <span v-if="available" ref="rootRef" class="relative shrink-0">
    <button
      type="button"
      class="relative flex h-10 sm:h-8 items-center gap-1 rounded-xl px-2 text-xs font-medium pressable"
      :class="open ? 'bg-[#FEF3C7] text-[#92400E] dark:bg-[#92400E]/30 dark:text-[#FCD34D]' : 'bg-[#F4F4F5] text-[#111113] hover:bg-[#EAEAEF] dark:hover:bg-white/10'"
      :aria-expanded="open"
      :aria-label="$t('chat.0253', { 0: unreadCount })"
      :title="$t('chat.0251')"
      @click="toggle"
    >
      <AtSign class="h-3.5 w-3.5 shrink-0" />
      <span class="hidden sm:inline">{{ $t('chat.0251') }}</span>
      <span
        v-if="unreadCount > 0"
        class="absolute -right-0.5 -top-0.5 sm:-right-1 sm:-top-1 min-w-[16px] rounded-full bg-[#F59E0B] px-1 text-center text-[10px] font-semibold leading-4 text-white"
      >{{ unreadCount > 99 ? '99+' : unreadCount }}</span>
    </button>

    <span
      v-if="open"
      data-testid="mentions-dropdown"
      class="fixed inset-x-3 top-[64px] z-30 block overflow-hidden rounded-2xl border border-[#E4E4E8] bg-white shadow-lg sm:absolute sm:inset-x-auto sm:right-0 sm:top-full sm:mt-1.5 sm:w-[300px] sm:max-w-[86vw]"
      role="menu"
      :aria-label="$t('chat.0254')"
    >
      <span class="flex items-center justify-between gap-2 border-b border-[#ECECEF] px-3 py-2">
        <span class="text-[12px] font-semibold text-[#111113]">{{ $t('chat.0251') }}</span>
        <button
          v-if="unreadCount > 0"
          type="button"
          data-testid="mentions-read-all"
          class="shrink-0 rounded-full px-2 py-1 text-[11px] font-medium text-[#92400E] hover:bg-[#FEF3C7] disabled:opacity-50 pressable dark:text-[#FCD34D] dark:hover:bg-[#92400E]/30"
          :disabled="markingAll"
          @click="markAllRead"
        >{{ $t('chat.0256') }}</button>
      </span>
      <span v-if="items.length === 0" class="block px-3 py-6 text-center text-[11.5px] text-[#8A8A93]">{{ $t('chat.0252') }}</span>
      <span v-else class="block max-h-[320px] overflow-y-auto feishu-scroll">
        <button
          v-for="item in items"
          :key="item.messageId"
          type="button"
          role="menuitem"
          class="block w-full border-b border-[#F4F4F6] px-3 py-2.5 text-left last:border-b-0 hover:bg-[#F7F7F8] dark:hover:bg-white/5"
          @click="pick(item)"
        >
          <span class="flex items-center gap-1.5 text-[11px] text-[#8A8A93]">
            <span v-if="!item.read" class="h-1.5 w-1.5 shrink-0 rounded-full bg-[#F59E0B]" />
            <span class="min-w-0 flex-1 truncate font-medium text-[#52525B]">{{ item.senderName }}</span>
            <span class="shrink-0 tabular-nums">{{ formatChatTime(item.createdAt) }}</span>
          </span>
          <span class="mt-0.5 line-clamp-2 block break-words text-[12.5px] leading-snug text-[#111113]">{{ item.summary }}</span>
        </button>
      </span>
    </span>
  </span>
</template>
