<script setup lang="ts">import { t as i18nText } from '@/i18n'

import { computed, nextTick, ref, watch } from 'vue'
import ChatComposer from '@/components/chat/ChatComposer.vue'
import ChatHeader from '@/components/chat/ChatHeader.vue'
import ChatSearchBar from '@/components/chat/ChatSearchBar.vue'
import ConnectionBanner from '@/components/chat/ConnectionBanner.vue'
import ChatMessageFeed from '@/components/chat/ChatMessageFeed.vue'
import LiveProgressBar from '@/components/chat/LiveProgressBar.vue'
import MediaLightboxModal from '@/components/chat/MediaLightboxModal.vue'
import { useWsStore } from '@/stores/ws'
import { useOutboxStore } from '@/stores/outbox'
import { useAuthStore } from '@/stores/auth'
import type { AgentOut, ChannelOut, InteractionOut, MessageOut, TaskOut } from '@/types/muse'

const props = defineProps<{
  channel: ChannelOut | null
  messages: MessageOut[]
  agents: AgentOut[]
  tasks: TaskOut[]
  interactions: InteractionOut[]
  ownerName: string
  hasMoreMessages?: boolean
  loadingOlder?: boolean
  loadingMessages?: boolean
}>()

const emit = defineEmits<{
  (e: 'send', payload: { content: string; mode: 'chat' | 'discuss'; attachmentIds: string[]; onFail?: () => void; onQueued?: () => void }): void
  (e: 'loadOlder'): void
  (e: 'toggleMute'): void
  (e: 'toggleDrawer'): void
  (e: 'openActivity'): void
  (e: 'toggleMobileNav'): void
  (e: 'backToList'): void
  (e: 'openAddMember'): void
  (e: 'openAddAgent'): void
  (e: 'goRoles'): void
  (e: 'openVmScreen', agentId?: number): void
  (e: 'createTaskFromMessage', msg: MessageOut): void
  (e: 'openCreateTask'): void
  (e: 'openSecret'): void
  (e: 'stopGenerating', agentId?: number): void
  (e: 'clearChannel'): void
  (e: 'deleteChannel'): void
  (e: 'chooseOption', payload: { messageId: number; option: string; widgetId?: string | null }): void
  (e: 'pinMessage', msg: MessageOut): void
  (e: 'deleteMessage', messageId: number): void
  (e: 'retryMessage', payload: { messageId: number; agentId?: number }): void
  (e: 'toast', payload: { text: string; tone: 'info' | 'success' | 'error' }): void
  (e: 'respondInteraction', payload: { id: number; action: 'approve' | 'reject' | 'continue' | 'decide'; choice_id?: string; note?: string; pin?: string }): void
  (e: 'openCloud', payload: { agentId: number; url: string }): void
}>()

const feedRef = ref<InstanceType<typeof ChatMessageFeed> | null>(null)
const composerRef = ref<InstanceType<typeof ChatComposer> | null>(null)
const lightboxUrl = ref<string | null>(null)
const videoPreview = ref<{ url: string; filename: string } | null>(null)
const searchOpen = ref(false)
const searchQuery = ref('')
const matchCursor = ref(0)
const highlightedMsgId = ref<number | null>(null)
const dragDepth = ref(0)
const isFileDragOver = ref(false)
const stageRef = ref<HTMLElement | null>(null)
const ws = useWsStore()
const outbox = useOutboxStore()
const auth = useAuthStore()
const pendingOutboxCount = computed(() => props.channel ? outbox.pendingForChannel(props.channel.id, auth.user?.username) : 0)

const channelMembers = computed(() => {
  if (!props.channel) return []
  const ids = new Set(props.channel.members.map((m) => m.agent_id))
  return props.agents.filter((a) => ids.has(a.id))
})
const onlineMemberCount = computed(() => channelMembers.value.filter((a) => !['offline', 'pending_handshake', 'auth_expired'].includes(a.status)).length)

const searchMatches = computed(() => {
  const q = searchQuery.value.trim().toLowerCase()
  if (!q) return []
  return props.messages.filter((m) => m.content.toLowerCase().includes(q) || m.sender_name.toLowerCase().includes(q))
})

function jumpToMessage(msgId: number) {
  highlightedMsgId.value = msgId
  feedRef.value?.jumpToMessage(msgId)
  window.setTimeout(() => { if (highlightedMsgId.value === msgId) highlightedMsgId.value = null }, 2400)
}

function stepSearch(delta: number) {
  const list = searchMatches.value
  if (!list.length) return
  matchCursor.value = (matchCursor.value + delta + list.length) % list.length
  jumpToMessage(list[matchCursor.value].id)
}

watch(searchQuery, () => {
  matchCursor.value = Math.max(0, searchMatches.value.length - 1)
  if (searchMatches.value.length) jumpToMessage(searchMatches.value[matchCursor.value].id)
})

watch(() => props.channel?.id, () => {
  searchOpen.value = false
  searchQuery.value = ''
})

function closeSearch(): void {
  searchOpen.value = false
  searchQuery.value = ''
  void nextTick(() => stageRef.value?.querySelector<HTMLTextAreaElement>('textarea')?.focus())
}

function toggleSearch(): void {
  searchOpen.value = !searchOpen.value
  if (!searchOpen.value) searchQuery.value = ''
}

defineExpose({ jumpToMessage, openLightbox: (url: string) => { videoPreview.value = null; lightboxUrl.value = url } })

function onQuote(payload: { sender: string; content: string }) {
  composerRef.value?.setQuote(payload.sender, payload.content)
}

function hasFilePayload(evt: DragEvent): boolean {
  return Array.from(evt.dataTransfer?.types ?? []).includes('Files')
}
function onDragEnter(evt: DragEvent) {
  if (!hasFilePayload(evt)) return
  evt.preventDefault(); dragDepth.value += 1; isFileDragOver.value = true
}
function onDragOver(evt: DragEvent) {
  if (!hasFilePayload(evt)) return
  evt.preventDefault(); if (evt.dataTransfer) evt.dataTransfer.dropEffect = 'copy'
}
function onDragLeave() {
  dragDepth.value = Math.max(0, dragDepth.value - 1); if (dragDepth.value === 0) isFileDragOver.value = false
}
async function onFileDrop(evt: DragEvent) {
  evt.preventDefault()
  const files = Array.from(evt.dataTransfer?.files ?? [])
  dragDepth.value = 0; isFileDragOver.value = false
  if (!files.length) return
  if (!props.channel) { emit('toast', { text: i18nText("chat.0155"), tone: 'info' }); return }
  await composerRef.value?.uploadFiles(files)
}
</script>

<template>
  <main ref="stageRef" class="relative flex-1 min-w-0 flex flex-col bg-white" @dragenter="onDragEnter" @dragover="onDragOver" @dragleave="onDragLeave" @drop="onFileDrop">
    <div v-if="isFileDragOver" class="pointer-events-none absolute inset-0 z-40 m-2 sm:m-3 rounded-2xl border-2 border-dashed border-[#18181B] bg-[#18181B]/5 backdrop-blur-[1px] flex items-center justify-center">
      <div class="px-4 py-3 rounded-xl bg-white/95 border border-[#EAEAEF] shadow-lg text-sm font-medium text-[#111113] text-center">{{ $t('chat.0156') }}</div>
    </div>
    <ChatHeader
      :channel="channel"
      :has-direct-agent="channelMembers.some((a) => a.transport === 'muse_direct')"
      :search-open="searchOpen"
      :online-member-count="onlineMemberCount"
      :mention-refresh-key="messages.length"
      @toggle-mobile-nav="emit('toggleMobileNav')"
      @back-to-list="emit('backToList')"
      @toggle-search="toggleSearch"
      @open-vm-screen="emit('openVmScreen')"
      @open-add-member="emit('openAddMember')"
      @toggle-mute="emit('toggleMute')"
      @clear-channel="emit('clearChannel')"
      @delete-channel="emit('deleteChannel')"
      @toggle-drawer="emit('toggleDrawer')"
      @jump-message="jumpToMessage"
    />

    <ConnectionBanner :state="ws.state" :reconnecting="ws.reconnecting" :pending-count="pendingOutboxCount" @reconnect="ws.reconnectNow()" />

    <ChatSearchBar v-if="searchOpen" v-model="searchQuery" :total="searchMatches.length" :cursor="matchCursor" @step="stepSearch" @close="closeSearch" />

    <ChatMessageFeed
      ref="feedRef"
      :messages="messages"
      :channel="channel"
      :agents="agents"
      :tasks="tasks"
      :interactions="interactions"
      :owner-name="ownerName"
      :has-more-messages="hasMoreMessages"
      :loading-older="loadingOlder"
      :loading-messages="loadingMessages"
      :highlighted-msg-id="highlightedMsgId"
      @load-older="emit('loadOlder')"
      @open-add-agent="emit('openAddAgent')"
      @open-add-member="emit('openAddMember')"
      @open-vm-screen="emit('openVmScreen', $event)"
      @go-roles="emit('goRoles')"
      @retry-message="emit('retryMessage', $event)"
      @choose-option="emit('chooseOption', $event)"
      @pin-message="emit('pinMessage', $event)"
      @delete-message="emit('deleteMessage', $event)"
      @create-task-from-message="emit('createTaskFromMessage', $event)"
      @respond-interaction="emit('respondInteraction', $event)"
      @open-cloud="emit('openCloud', $event)"
      @quote="onQuote"
      @preview-image="lightboxUrl = $event"
      @preview-video="videoPreview = $event; lightboxUrl = null"
    />
    <LiveProgressBar :channel-id="channel?.id ?? null" :members="channelMembers" :messages="messages" @open-activity="emit('openActivity')" />

    <ChatComposer
      ref="composerRef"
      :channel="channel"
      :channel-members="channelMembers"
      :messages="messages"
      @send="emit('send', $event)"
      @open-create-task="emit('openCreateTask')"
      @open-secret="emit('openSecret')"
      @stop-generating="emit('stopGenerating')"
      @clear-channel="emit('clearChannel')"
      @toggle-mute="emit('toggleMute')"
      @toast="emit('toast', $event)"
    />

    <MediaLightboxModal :image-url="lightboxUrl" :video="videoPreview" @close="lightboxUrl = null; videoPreview = null" />
  </main>
</template>
