<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, onUpdated, ref, watch } from 'vue'
import FeishuCard from '@/components/shared/FeishuCard.vue'
import MessageBubble from '@/components/chat/MessageBubble.vue'
import AgentAvatar from '@/components/shared/AgentAvatar.vue'
import ChatScrollControls from '@/components/chat/ChatScrollControls.vue'
import SkeletonList from '@/components/shared/SkeletonList.vue'
import YoloNoticePill from '@/components/shared/YoloNoticePill.vue'
import OnboardingGuideCard from '@/components/chat/OnboardingGuideCard.vue'
import { formatChatTime, formatDateDivider, localDayKey } from '@/utils/chatTime'
import { computeVirtualWindow, estimateMessageHeight, prefixSums } from '@/utils/virtualWindow'
import type { AgentOut, ChannelOut, InteractionOut, MessageOut, TaskOut } from '@/types/muse'

const props = defineProps<{
  messages: MessageOut[]
  channel: ChannelOut | null
  agents: AgentOut[]
  tasks: TaskOut[]
  interactions: InteractionOut[]
  ownerName: string
  hasMoreMessages?: boolean
  loadingOlder?: boolean
  loadingMessages?: boolean
  highlightedMsgId?: number | null
}>()

const emit = defineEmits<{
  (e: 'loadOlder'): void
  (e: 'openAddAgent'): void
  (e: 'openAddMember'): void
  (e: 'openVmScreen', agentId?: number): void
  (e: 'goRoles'): void
  (e: 'retryMessage', payload: { messageId: number; agentId?: number }): void
  (e: 'chooseOption', payload: { messageId: number; option: string; widgetId?: string | null }): void
  (e: 'pinMessage', msg: MessageOut): void
  (e: 'deleteMessage', messageId: number): void
  (e: 'createTaskFromMessage', msg: MessageOut): void
  (e: 'respondInteraction', payload: { id: number; action: 'approve' | 'reject' | 'continue' | 'decide'; choice_id?: string; note?: string; pin?: string }): void
  (e: 'openCloud', payload: { agentId: number; url: string }): void
  (e: 'quote', payload: { sender: string; content: string }): void
  (e: 'previewImage', url: string): void
  (e: 'previewVideo', payload: { url: string; filename: string }): void
}>()
const feedRef = ref<HTMLElement | null>(null)
const listRef = ref<HTMLElement | null>(null)
const isNearBottom = ref(true)
const showScrollTop = ref(false)
const unreadBelow = ref(0)
let anchor: { id: number; offset: number } | null = null
let observer: ResizeObserver | null = null
/** Stop following streaming output after the user scrolls up; resume only at the bottom or after sending a message. */
let stickToBottom = true
let lastScrollTop = 0

/**
 * Message-list virtualization (#38): above the threshold only the
 * viewport window (plus overscan) is in the DOM; spacers stand in for
 * the rest using measured row heights where available. Below the
 * threshold the list renders in full, exactly as before.
 */
const VIRTUAL_THRESHOLD = 90
const DATE_DIVIDER_HEIGHT = 44
const scrollTopState = ref(0)
const viewportHeightState = ref(0)
const measuredHeights = new Map<number, number>()
const measuredVersion = ref(0)
const virtualEnabled = computed(() => props.messages.length > VIRTUAL_THRESHOLD)
const itemHeights = computed(() => {
  void measuredVersion.value
  return props.messages.map((msg, idx) => {
    const measured = measuredHeights.get(msg.id)
    if (measured !== undefined) return measured
    const margin = idx === 0 ? 0 : isGrouped(idx) ? 4 : 16
    return estimateMessageHeight(msg.content, msg.sender_type)
      + margin + (showDateDivider(idx) ? DATE_DIVIDER_HEIGHT : 0)
  })
})
const windowRange = computed(() => {
  if (!virtualEnabled.value) {
    return { start: 0, end: props.messages.length, topSpacer: 0, bottomSpacer: 0, totalHeight: 0 }
  }
  return computeVirtualWindow(
    itemHeights.value, scrollTopState.value, viewportHeightState.value || 600, 800,
  )
})
const visibleMessages = computed(() =>
  props.messages
    .slice(windowRange.value.start, windowRange.value.end)
    .map((msg, i) => ({ msg, idx: windowRange.value.start + i })),
)

let measuring = false
function measureRows() {
  if (!virtualEnabled.value || measuring || !feedRef.value) return
  measuring = true
  try {
    const feedTop = feedRef.value.getBoundingClientRect().top
    const indexById = new Map(props.messages.map((m, i) => [m.id, i]))
    let changed = false
    let deltaAboveViewport = 0
    for (const node of messageNodes()) {
      if (!node.offsetHeight) continue
      const id = Number(node.dataset.msgId)
      const idx = indexById.get(id)
      if (idx === undefined) continue
      const marginTop = Number.parseFloat(getComputedStyle(node).marginTop) || 0
      const height = node.offsetHeight + marginTop
        + (showDateDivider(idx) ? DATE_DIVIDER_HEIGHT : 0)
      const previous = itemHeights.value[idx]
      if (Math.abs(height - (measuredHeights.get(id) ?? previous)) < 1) continue
      measuredHeights.delete(id)
      measuredHeights.set(id, height)
      // Bound the cache on very long sessions (oldest measurements go
      // first; those rows fall back to estimates until re-rendered).
      while (measuredHeights.size > 3000) {
        const oldest = measuredHeights.keys().next().value
        if (oldest === undefined) break
        measuredHeights.delete(oldest)
      }
      changed = true
      // A row wholly above the viewport changing height shifts everything
      // below it; compensate scroll so the visible anchor does not jump.
      if (node.getBoundingClientRect().bottom <= feedTop + 1) {
        deltaAboveViewport += height - previous
      }
    }
    if (changed) {
      measuredVersion.value += 1
      if (deltaAboveViewport && !stickToBottom && feedRef.value) {
        feedRef.value.scrollTop += deltaAboveViewport
        scrollTopState.value = feedRef.value.scrollTop
        lastScrollTop = feedRef.value.scrollTop
      }
    }
  } finally {
    measuring = false
  }
}

const interactionByMessageId = computed(() => new Map(props.interactions.map((item) => [item.message_id, item])))
const taskById = computed(() => new Map(props.tasks.map((item) => [item.id, item])))
const agentById = computed(() => new Map(props.agents.map((item) => [item.id, item])))

function messageNodes(): HTMLElement[] {
  return Array.from(feedRef.value?.querySelectorAll<HTMLElement>('[data-msg-id]') ?? [])
}

/** Record the first message in the viewport and its offset so it stays anchored after older messages are prepended. */
function firstVisible(): { id: number; offset: number } | null {
  const feed = feedRef.value
  if (!feed) return null
  const top = feed.getBoundingClientRect().top
  for (const node of messageNodes()) {
    const rect = node.getBoundingClientRect()
    if (rect.bottom > top + 1) return { id: Number(node.dataset.msgId), offset: rect.top - top }
  }
  return null
}

function rememberAnchor() {
  anchor = firstVisible()
}

function restoreAnchor(target = anchor) {
  const feed = feedRef.value
  if (!feed || !target) return
  const node = feed.querySelector<HTMLElement>(`[data-msg-id="${target.id}"]`)
  if (!node) return
  const delta = node.getBoundingClientRect().top - feed.getBoundingClientRect().top - target.offset
  if (Math.abs(delta) >= 1) feed.scrollTop += delta
  anchor = firstVisible()
}

function syncScrollState() {
  const feed = feedRef.value
  if (!feed) return
  scrollTopState.value = feed.scrollTop
  viewportHeightState.value = feed.clientHeight
  const distance = feed.scrollHeight - feed.scrollTop - feed.clientHeight
  const scrolledUp = feed.scrollTop < lastScrollTop - 2
  isNearBottom.value = distance < 120
  showScrollTop.value = feed.scrollTop > 360
  if (scrolledUp) stickToBottom = false
  else if (distance < 24) stickToBottom = true
  else stickToBottom = false
  lastScrollTop = feed.scrollTop
  if (isNearBottom.value) unreadBelow.value = 0
  if (stickToBottom) anchor = null
  else rememberAnchor()
}

function scrollToBottom(smooth = false) {
  const feed = feedRef.value
  if (!feed) return
  if (smooth && typeof feed.scrollTo === 'function') feed.scrollTo({ top: feed.scrollHeight, behavior: 'smooth' })
  else feed.scrollTop = feed.scrollHeight
  unreadBelow.value = 0
  isNearBottom.value = true
  stickToBottom = true
  anchor = null
  lastScrollTop = feed.scrollTop
  scrollTopState.value = feed.scrollTop
  viewportHeightState.value = feed.clientHeight
}

function scrollToTop() {
  const feed = feedRef.value
  if (!feed) return
  scrollTopState.value = 0
  if (typeof feed.scrollTo === 'function') feed.scrollTo({ top: 0, behavior: 'smooth' })
  else feed.scrollTop = 0
}

function jumpToMessage(msgId: number) {
  const idx = props.messages.findIndex((m) => m.id === msgId)
  if (idx >= 0 && virtualEnabled.value
    && (idx < windowRange.value.start || idx >= windowRange.value.end)) {
    // Target is not rendered: move the window to its estimated offset
    // first, then let scrollIntoView fine-tune once it exists.
    const offset = prefixSums(itemHeights.value)[idx]
    const target = Math.max(0, offset - (viewportHeightState.value || 600) / 2)
    scrollTopState.value = target
    stickToBottom = false
    if (feedRef.value) feedRef.value.scrollTop = target
  }
  nextTick(() => {
    const node = feedRef.value?.querySelector<HTMLElement>(`[data-msg-id="${msgId}"]`)
    node?.scrollIntoView?.({ behavior: 'smooth', block: 'center' })
    if (feedRef.value) scrollTopState.value = feedRef.value.scrollTop
  })
}

const renderSignature = () => {
  const list = props.messages
  const first = list[0]
  const last = list[list.length - 1]
  return `${list.length}:${first?.id ?? 0}:${last?.id ?? 0}:${last?.content.length ?? 0}:${last?.sender_type ?? ''}`
}

let prependChannelId: number | null = null
watch(
  () => `${props.messages.length}:${props.messages[0]?.id ?? 0}`,
  (signature, previous) => {
    const channelId = props.channel?.id ?? null
    const sameChannel = prependChannelId === channelId
    prependChannelId = channelId
    if (!previous || !sameChannel || !virtualEnabled.value || stickToBottom) return
    const [length, firstId] = signature.split(':').map(Number)
    const [prevLength, prevFirstId] = previous.split(':').map(Number)
    if (length <= prevLength || firstId === prevFirstId) return
    // Older messages prepended: shift the window by their height so the
    // same messages stay rendered; restoreAnchor then fixes the exact
    // scroll position against the real DOM.
    const added = itemHeights.value
      .slice(0, length - prevLength)
      .reduce((sum, h) => sum + h, 0)
    scrollTopState.value += added
  },
  { flush: 'pre' },
)

watch(renderSignature, async (signature, previous) => {
  const prevLength = Number(previous?.split(':')[0] ?? signature.split(':')[0])
  const length = Number(signature.split(':')[0])
  const shouldFollow = stickToBottom
  const previousAnchor = anchor ?? firstVisible()
  const last = props.messages[length - 1]
  const first = props.messages[0]
  const firstId = first?.id ?? 0
  const prevFirstId = Number(previous?.split(':')[1] ?? firstId)
  const prepended = length > prevLength && firstId !== prevFirstId
  await nextTick()
  if (shouldFollow || last?.sender_type === 'human') {
    scrollToBottom(false)
    return
  }
  if (length > prevLength && !prepended) unreadBelow.value += length - prevLength
  restoreAnchor(previousAnchor)
})

watch(() => props.channel?.id, async () => {
  // Render the tail window immediately instead of flashing the head of
  // a long history before scrollToBottom runs.
  scrollTopState.value = Number.MAX_SAFE_INTEGER
  isNearBottom.value = true
  showScrollTop.value = false
  unreadBelow.value = 0
  anchor = null
  stickToBottom = true
  lastScrollTop = 0
  await nextTick()
  scrollToBottom(false)
})

function onViewportResize() {
  if (!feedRef.value) return
  viewportHeightState.value = feedRef.value.clientHeight
  measureRows()
  if (stickToBottom) scrollToBottom(false)
  else restoreAnchor()
}

onUpdated(() => measureRows())

onMounted(async () => {
  await nextTick()
  scrollToBottom(false)
  if (typeof ResizeObserver !== 'undefined') {
    observer = new ResizeObserver(onViewportResize)
    if (feedRef.value) observer.observe(feedRef.value)
    if (listRef.value) observer.observe(listRef.value)
  }
})

onBeforeUnmount(() => {
  observer?.disconnect()
  observer = null
})

function agentDisplayLabel(msg: MessageOut): string {
  if (msg.sender_type === 'human') return props.ownerName
  const agent = msg.sender_id ? agentById.value.get(msg.sender_id) : undefined
  return agent && agent.display_name ? agent.display_name : msg.sender_name
}

function isGrouped(idx: number): boolean {
  if (idx === 0 || showDateDivider(idx)) return false
  const prev = props.messages[idx - 1]
  const cur = props.messages[idx]
  if (!prev || prev.sender_type === 'system' || cur.sender_type === 'system') return false
  if (prev.sender_type !== cur.sender_type || prev.sender_id !== cur.sender_id || prev.sender_name !== cur.sender_name) return false
  return Math.abs(new Date(cur.created_at).getTime() - new Date(prev.created_at).getTime()) < 5 * 60 * 1000
}

function showDateDivider(idx: number): boolean {
  return idx === 0 || localDayKey(props.messages[idx].created_at) !== localDayKey(props.messages[idx - 1].created_at)
}

function onQuote(msg: MessageOut) {
  emit('quote', { sender: msg.sender_type === 'human' ? props.ownerName : `@${msg.sender_name}`, content: msg.content })
}

defineExpose({ scrollToBottom, jumpToMessage, firstVisibleId: () => firstVisible()?.id ?? null, isNearBottom, renderedRange: () => ({ ...windowRange.value, total: props.messages.length }) })
</script>
<template>
  <div class="relative flex-1 min-h-0 flex flex-col min-w-0">
    <div ref="feedRef" data-testid="chat-feed" class="flex-1 min-w-0 w-full overflow-y-auto overflow-x-hidden overscroll-contain feishu-scroll px-3 sm:px-6 py-4 sm:py-5 chat-feed-bg" style="overflow-anchor: none" @scroll="syncScrollState">
      <div ref="listRef" class="w-full max-w-[780px] mx-auto min-w-0" :class="{ 'virtual-list': virtualEnabled }">
        <div v-if="hasMoreMessages" class="text-center pb-4">
          <button :disabled="loadingOlder" class="px-3 py-1 rounded-full bg-[#F4F4F5] hover:bg-[#EAEAEF] text-[11px] text-[#52525B] font-medium disabled:opacity-50" @click="emit('loadOlder')">
            {{ loadingOlder ? $t('chat.0143') : $t('chat.0144') }}
          </button>
        </div>
        <OnboardingGuideCard
          v-if="messages.length === 0 && !loadingMessages"
          :agents="agents"
          @add-agent="emit('openAddAgent')"
          @open-vm="emit('openVmScreen')"
          @go-roles="emit('goRoles')"
        />
        <SkeletonList v-else-if="loadingMessages && messages.length === 0" :rows="4" />

        <div v-if="virtualEnabled && windowRange.topSpacer > 0" data-testid="virtual-top-spacer" aria-hidden="true" :style="{ height: `${windowRange.topSpacer}px` }" />
        <template v-for="{ msg, idx } in visibleMessages" :key="msg.id">
          <div v-if="showDateDivider(idx)" class="flex items-center justify-center py-3">
            <span class="px-2.5 py-0.5 rounded-full bg-[#F4F4F5] text-[11px] text-[#8A8A93] font-medium">{{ formatDateDivider(msg.created_at) }}</span>
          </div>

          <YoloNoticePill v-if="msg.content.startsWith($t('chat.0145'))" :data-msg-id="msg.id" :content="msg.content" :time="formatChatTime(msg.created_at)" />

          <div v-else-if="msg.sender_type === 'system' && msg.msg_type !== 'secret_receipt'" :data-msg-id="msg.id" class="text-center text-[11.5px] text-[#8A8A93] py-2 space-y-1 rounded-xl transition-[background-color,box-shadow] duration-500" :class="highlightedMsgId === msg.id ? 'ring-2 ring-[#18181B]/20 bg-[#F4F4F5] p-1.5' : ''">
            <span class="inline-block px-3 py-1 rounded-full bg-[#F4F4F5]">{{ msg.content }}</span>
            <div v-if="msg.meta?.retry_message_id">
              <button class="px-2.5 py-0.5 rounded-full bg-[#18181B] text-white text-[11px] font-medium" @click="emit('retryMessage', { messageId: msg.meta!.retry_message_id!, agentId: msg.meta?.failed_agent_id })">{{ $t('chat.0146') }}</button>
            </div>
          </div>

          <div
            v-else
            :data-msg-id="msg.id"
            class="msg-row flex items-start gap-2.5 rounded-xl transition-[background-color,box-shadow] duration-500 min-w-0 max-w-full"
            :class="[msg.sender_type === 'human' ? 'flex-row-reverse' : '', isGrouped(idx) ? 'mt-1' : 'mt-4 first:mt-0', highlightedMsgId === msg.id ? 'ring-2 ring-[#2563EB]/30 bg-[#EFF6FF]/60 p-1.5 -m-1.5' : '']"
          >
            <AgentAvatar
              v-if="!isGrouped(idx) && msg.sender_type === 'agent' && msg.sender_id"
              :agent-id="msg.sender_id" :name="agentDisplayLabel(msg)" :agent-status="msg.sender_id ? agentById.get(msg.sender_id)?.status : null" :agent-step="msg.sender_id ? agentById.get(msg.sender_id)?.current_step : null" :agent-progress="msg.sender_id ? agentById.get(msg.sender_id)?.progress : null" :custom-avatar-url="msg.sender_id ? agentById.get(msg.sender_id)?.custom_avatar_url : null" :enable-native="msg.sender_id ? agentById.get(msg.sender_id)?.transport === 'muse_direct' : false"
              tone-class="bg-[#ECEEF2] text-[#27272A] ring-1 ring-black/[0.06]"
              class="w-7 h-7 rounded-full text-[11px] font-semibold mt-0.5"
            />
            <div
              v-else-if="!isGrouped(idx)"
              class="w-7 h-7 rounded-full text-[11px] font-semibold flex items-center justify-center shrink-0 mt-0.5"
              :class="msg.sender_type === 'human' ? 'bg-[#18181B] text-white' : 'bg-[#ECEEF2] text-[#27272A] ring-1 ring-black/[0.06]'"
            >
              {{ (msg.sender_type === 'human' ? ownerName : msg.sender_name).slice(0, 2).toUpperCase() }}
            </div>
            <div v-else class="w-7 shrink-0" aria-hidden="true" />
            <div class="space-y-1 min-w-0 flex-1 flex flex-col" :class="msg.sender_type === 'human' ? 'items-end' : 'items-start'">
              <div v-if="!isGrouped(idx)" class="text-[11.5px] text-[#8A8A93] flex items-center gap-1.5 whitespace-nowrap max-w-full overflow-hidden" :class="msg.sender_type === 'human' ? 'flex-row-reverse' : ''">
                <b class="text-[#111113] font-medium truncate">{{ agentDisplayLabel(msg) }}</b>
                <span v-if="msg.meta?.proactive_push" class="px-1.5 rounded bg-[#EBF2EE] text-[#1F4A37] text-[10px] font-medium shrink-0">{{ $t('chat.0147') }}</span>
                <button v-if="msg.hop_count > 0" type="button" :title="$t('common.1526')" class="px-1.5 rounded bg-[#FEF3C7] text-[#92400E] text-[10px] font-medium transition shrink-0" @click="channel?.channel_type === 'group' && emit('openAddMember')">{{ $t('chat.0148') }}{{ msg.hop_count }}/{{ channel?.max_hops || 6 }}
                </button>
                <span class="tabular-nums shrink-0">{{ formatChatTime(msg.created_at) }}</span>
              </div>

              <FeishuCard v-if="msg.msg_type === 'approval' && interactionByMessageId.get(msg.id)" :interaction="interactionByMessageId.get(msg.id)" @respond="emit('respondInteraction', $event)" @open-cloud="emit('openCloud', $event)" />
              <FeishuCard
                v-else-if="msg.msg_type === 'task_card' && msg.task_id && taskById.get(msg.task_id)"
                :task="taskById.get(msg.task_id)"
                :assignee-handle="taskById.get(msg.task_id)?.assignee_agent_id ? agentById.get(taskById.get(msg.task_id)!.assignee_agent_id!)?.handle : undefined"
              />
              <MessageBubble
                v-else
                :msg="msg"
                :agents="agents"
                @quote="onQuote"
                @pin-memory="emit('pinMessage', $event)"
                @delete="emit('deleteMessage', $event)"
                @choose="emit('chooseOption', $event)"
                @preview-image="emit('previewImage', $event)"
                @preview-video="emit('previewVideo', $event)"
                @create-task="emit('createTaskFromMessage', $event)"
                @retry="emit('retryMessage', $event)"
              />
            </div>
          </div>
        </template>
        <div v-if="virtualEnabled && windowRange.bottomSpacer > 0" data-testid="virtual-bottom-spacer" aria-hidden="true" :style="{ height: `${windowRange.bottomSpacer}px` }" />
      </div>
    </div>

    <ChatScrollControls :show-top="showScrollTop" :show-bottom="!isNearBottom" :unread-below="unreadBelow" @top="scrollToTop" @bottom="scrollToBottom(true)" />
  </div>
</template>
