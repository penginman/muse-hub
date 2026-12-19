<script setup lang="ts">import { t as i18nText } from '@/i18n'

import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import ComposerToolSheet from '@/components/chat/ComposerToolSheet.vue'
import ComposerToolbar from './ComposerToolbar.vue'
import ComposerAttachmentStrip from './ComposerAttachmentStrip.vue'
import ComposerRecordingBanner from './ComposerRecordingBanner.vue'
import { mediaApi } from '@/api/media'
import { ApiError } from '@/api/client'
import type { AgentOut, ChannelOut, MessageAttachment, MessageOut } from '@/types/muse'
import { applyMentionSelection, mentionQuery, mentionCandidatesFor, slashQuery, slashCandidatesFor, type SlashCommand } from '@/utils/chatComposer'
import { useFileDropUpload } from '@/composables/useFileDropUpload'
import { loadComposerDrafts, saveComposerDrafts } from '@/utils/composerDrafts'
const props = defineProps<{
  channel: ChannelOut | null
  channelMembers: AgentOut[]
  messages?: MessageOut[]
}>()
const dictationAgentId = computed(
  () => props.channelMembers.find((m) => m.transport === 'muse_direct')?.id ?? 0,
)
const emit = defineEmits<{
  (e: 'send', payload: { content: string; mode: 'chat' | 'discuss'; attachmentIds: string[]; onFail?: () => void; onQueued?: () => void }): void
  (e: 'openCreateTask'): void
  (e: 'openSecret'): void
  (e: 'stopGenerating'): void
  (e: 'clearChannel'): void
  (e: 'toggleMute'): void
  (e: 'toast', payload: { text: string; tone: 'info' | 'success' | 'error' }): void
}>()
const draftsByChannel = ref<Record<number, string>>(loadComposerDrafts())
const draft = computed({ get: () => props.channel ? draftsByChannel.value[props.channel.id] ?? '' : '', set: (text: string) => { if (props.channel) draftsByChannel.value[props.channel.id] = text } })
const mentionOpen = ref(false)
const mentionIndex = ref(0)
const slashOpen = ref(false)
const slashIndex = ref(0)
const toolSheetOpen = ref(false)
const uploads = ref(new Set<number>())
const uploading = computed(() => uploads.value.has(props.channel?.id ?? 0))
const sendingChannels = ref(new Set<number>())
const sending = computed(() => sendingChannels.value.has(props.channel?.id ?? 0))
const canSend = computed(() => !!props.channel && !uploading.value && !sending.value && !!(draft.value.trim() || pendingAttachments.value.length))
const attachmentsByChannel = ref<Record<number, MessageAttachment[]>>({})
const pendingAttachments = computed<MessageAttachment[]>({ get: () => (props.channel ? attachmentsByChannel.value[props.channel.id] ?? [] : []), set: (value) => { if (props.channel) attachmentsByChannel.value[props.channel.id] = value } })
const inputRef = ref<HTMLTextAreaElement | null>(null)
const rootRef = ref<HTMLElement | null>(null)
const fileInputRef = ref<HTMLInputElement | null>(null)
const toolbarRef = ref<InstanceType<typeof ComposerToolbar> | null>(null)
const dictation = ref<{ state: 'idle' | 'requesting' | 'recording' | 'uploading'; seconds: number }>({ state: 'idle', seconds: 0 })
type PendingSend = { channelId: number; snapshot: string; content: string; attachmentIds: string[]; baseline: number }
const pendingByChannel = ref<Record<number, PendingSend>>({})
const expiryTimers = new Map<number, number>()
const currentPending = computed(() => pendingByChannel.value[props.channel?.id ?? 0])
function clearPendingSend(channelId: number) {
  delete pendingByChannel.value[channelId]
  sendingChannels.value.delete(channelId)
  window.clearTimeout(expiryTimers.get(channelId))
  expiryTimers.delete(channelId)
}
function resizeInput() {
  const el = inputRef.value
  if (!el) return
  el.style.height = 'auto'
  el.style.height = `${Math.min(el.scrollHeight, 132)}px`
}
const mentionMatch = computed(() => mentionQuery(draft.value))
const mentionCandidates = computed(() => mentionCandidatesFor(props.channelMembers, mentionMatch.value))
const slashMatch = computed(() => slashQuery(draft.value))
const slashCandidates = computed(() => slashCandidatesFor(slashMatch.value))
let draftSaveTimer: number | null = null
watch(draftsByChannel, (value) => {
  // Debounce writes; typing should not hit localStorage on every keystroke.
  if (draftSaveTimer !== null) window.clearTimeout(draftSaveTimer)
  draftSaveTimer = window.setTimeout(() => {
    draftSaveTimer = null
    saveComposerDrafts(value)
  }, 300)
}, { deep: true })
watch(draft, (value) => {
  mentionOpen.value = props.channel?.channel_type === 'group' && mentionMatch.value !== null
  slashOpen.value = /^\/([a-z]*)$/i.test(value)
  mentionIndex.value = 0
  slashIndex.value = 0
  nextTick(resizeInput)
})
watch(() => props.channel?.id, () => {
  toolSheetOpen.value = false
  mentionOpen.value = false
  slashOpen.value = false
  nextTick(resizeInput)
}, { immediate: true })
function flushDrafts() {
  if (draftSaveTimer !== null) window.clearTimeout(draftSaveTimer)
  draftSaveTimer = null
  saveComposerDrafts(draftsByChannel.value)
}
function onDocPointerDown(event: PointerEvent) {
  if (!mentionOpen.value && !slashOpen.value) return
  const target = event.target as Node | null
  if (target && rootRef.value?.contains(target)) return
  // Clicking anywhere outside the composer dismisses the @ / slash dropdowns;
  // the draft is untouched, and typing again reopens them via watch(draft).
  mentionOpen.value = false
  slashOpen.value = false
}
onMounted(() => {
  resizeInput()
  // A refresh inside the 300ms debounce window must not lose the last input.
  window.addEventListener('beforeunload', flushDrafts)
  document.addEventListener('pointerdown', onDocPointerDown)
})
function insertText(text: string) {
  draft.value += text
  inputRef.value?.focus()
}
function onDictated(text: string, meta: { agentId: number; channelId: number }) {
  if (!meta.channelId) return
  draftsByChannel.value[meta.channelId] = (draftsByChannel.value[meta.channelId] ?? '') + text
  if (meta.channelId !== props.channel?.id) emit('toast', { text: i18nText("chat.0116"), tone: 'info' })
}
function startMention() {
  if (props.channel?.channel_type !== 'group') return
  const prefix = draft.value && !/\s$/.test(draft.value) ? ' ' : ''
  draft.value = `${draft.value}${prefix}@`
  nextTick(() => { mentionOpen.value = true; mentionIndex.value = 0; inputRef.value?.focus() })
}
function chooseMention(member: { handle: string }) {
  draft.value = applyMentionSelection(draft.value, member.handle)
  mentionOpen.value = false
  nextTick(() => inputRef.value?.focus())
}
function runSlash(item: SlashCommand) {
  slashOpen.value = false
  if (item.action === 'discuss') {
    draft.value = `${item.cmd} `
    nextTick(() => inputRef.value?.focus())
    return
  }
  draft.value = ''
  if (item.action === 'task') emit('openCreateTask')
  else if (item.action === 'secret') emit('openSecret')
  else if (item.action === 'clear') emit('clearChannel')
  else if (item.action === 'mute') emit('toggleMute')
}
function onToolAction(action: 'mention' | 'upload' | 'secret' | 'discuss' | 'task' | 'clear') {
  if (action === 'mention') startMention()
  else if (action === 'upload') fileInputRef.value?.click()
  else if (action === 'secret') emit('openSecret')
  else if (action === 'discuss') insertText('/discuss ')
  else if (action === 'task') emit('openCreateTask')
  else { draft.value = ''; mentionOpen.value = false; slashOpen.value = false }
}
function setQuote(sender: string, content: string) {
  const snippet = content.replace(/\s+/g, ' ').slice(0, 60)
  draft.value = `> ${sender}: ${snippet}\n${draft.value}`
  inputRef.value?.focus()
}
function onKeydown(event: KeyboardEvent) {
  if (event.isComposing || event.keyCode === 229) return
  if (mentionOpen.value) {
    if (event.key === 'Escape') { event.preventDefault(); mentionOpen.value = false; return }
    if (mentionCandidates.value.length) {
      if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
        event.preventDefault()
        const delta = event.key === 'ArrowDown' ? 1 : -1
        mentionIndex.value = (mentionIndex.value + delta + mentionCandidates.value.length) % mentionCandidates.value.length
        return
      }
      if (event.key === 'Enter' || event.key === 'Tab') {
        event.preventDefault()
        chooseMention(mentionCandidates.value[mentionIndex.value])
        return
      }
    }
  }
  if (slashOpen.value) {
    if (event.key === 'Escape') { event.preventDefault(); slashOpen.value = false; return }
    if (slashCandidates.value.length) {
      if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
        event.preventDefault()
        const delta = event.key === 'ArrowDown' ? 1 : -1
        slashIndex.value = (slashIndex.value + delta + slashCandidates.value.length) % slashCandidates.value.length
        return
      }
      if (event.key === 'Enter') {
        event.preventDefault()
        runSlash(slashCandidates.value[slashIndex.value])
        return
      }
    }
  }
  if (event.key === 'Enter' && !event.shiftKey) {
    const isTouchMobile = window.matchMedia('(max-width: 639px), (pointer: coarse)').matches
    if (isTouchMobile) return
    event.preventDefault()
    submitMessage()
  }
}
async function uploadFiles(files: FileList | File[]) {
  const list = Array.from(files)
  const channelId = props.channel?.id
  if (!list.length || !channelId || uploading.value) return
  if (list.length > 4) emit('toast', { text: i18nText('chat.0259'), tone: 'info' })
  uploads.value.add(channelId)
  emit('toast', { text: i18nText("chat.0117", { 0: Math.min(list.length, 4) }), tone: 'info' })
  try {
    for (const file of list.slice(0, 4)) {
      const uploaded = await mediaApi.upload(file)
      const bucket = attachmentsByChannel.value[channelId] ?? (attachmentsByChannel.value[channelId] = [])
      bucket.push(uploaded)
    }
    emit('toast', { text: i18nText("chat.0118", { 0: Math.min(list.length, 4) }), tone: 'success' })
  } catch (err) {
    emit('toast', { text: err instanceof ApiError ? err.message : i18nText("chat.0119"), tone: 'error' })
  } finally {
    uploads.value.delete(channelId)
    if (fileInputRef.value) fileInputRef.value.value = ''
  }
}
const { isDragOver, onDragEnter, onDragOver, onDragLeave, onDrop } = useFileDropUpload((files) => void uploadFiles(files))
function onPaste(evt: ClipboardEvent) {
  const files = evt.clipboardData?.files
  if (files && files.length > 0) {
    evt.preventDefault()
    const text = evt.clipboardData?.getData('text/plain') ?? ''
    if (text) insertText(text)
    void uploadFiles(files)
  }
}
function confirmSent() {
  const channelId = props.channel?.id
  const pending = channelId ? pendingByChannel.value[channelId] : undefined
  if (!channelId || !pending) return
  const sent = (props.messages ?? []).some((msg) => msg.id > pending.baseline && msg.sender_type === 'human' && msg.content.trim() === pending.content)
  if (!sent) return
  if (draft.value === pending.snapshot) draft.value = ''
  else if (pending.snapshot && draft.value.startsWith(pending.snapshot)) draft.value = draft.value.slice(pending.snapshot.length)
  const bucket = attachmentsByChannel.value[channelId]
  if (bucket) attachmentsByChannel.value[channelId] = bucket.filter((att) => !pending.attachmentIds.includes(att.file_id))
  clearPendingSend(channelId)
}
watch(() => (props.messages ?? []).map((msg) => msg.id).join(','), confirmSent)
function onDictationState(payload: { state: 'idle' | 'requesting' | 'recording' | 'uploading'; seconds: number }) { dictation.value = payload }
function cancelDictation() { toolbarRef.value?.cancelDictation(); dictation.value = { state: 'idle', seconds: 0 } }
function submitMessage() {
  const content = draft.value.trim()
  if (!canSend.value) return
  const mode = content.toLowerCase().startsWith('/discuss') ? 'discuss' : 'chat'
  const attachmentIds = pendingAttachments.value.map((a) => a.file_id)
  const channelId = props.channel!.id
  sendingChannels.value.add(channelId)
  pendingByChannel.value[channelId] = {
    channelId, snapshot: draft.value, content: content || i18nText("chat.0120"), attachmentIds,
    baseline: Math.max(0, ...(props.messages ?? []).map((msg) => msg.id)),
  }
  window.clearTimeout(expiryTimers.get(channelId))
  expiryTimers.set(channelId, window.setTimeout(() => {
    const pending = pendingByChannel.value[channelId]
    if (pending && props.channel?.id === channelId && draft.value === pending.snapshot) {
      emit('toast', { text: i18nText("chat.0121"), tone: 'error' })
    }
    clearPendingSend(channelId)
  }, 15000))
  emit('send', {
    content: content || (pendingAttachments.value.length ? i18nText("chat.0120") : ''),
    mode,
    attachmentIds,
    onFail: () => clearPendingSend(channelId),
    // Queued in the offline outbox: the text now lives there, so clear
    // the draft/attachments exactly as a confirmed send would.
    onQueued: () => {
      const pending = pendingByChannel.value[channelId]
      if (pending) {
        if (draftsByChannel.value[channelId] === pending.snapshot) draftsByChannel.value[channelId] = ''
        else if (pending.snapshot && draftsByChannel.value[channelId]?.startsWith(pending.snapshot)) {
          draftsByChannel.value[channelId] = draftsByChannel.value[channelId].slice(pending.snapshot.length)
        }
        const bucket = attachmentsByChannel.value[channelId]
        if (bucket) attachmentsByChannel.value[channelId] = bucket.filter((att) => !pending.attachmentIds.includes(att.file_id))
      }
      clearPendingSend(channelId)
    },
  })
  mentionOpen.value = false
  slashOpen.value = false
}
onBeforeUnmount(() => {
  expiryTimers.forEach((t) => window.clearTimeout(t)); expiryTimers.clear()
  window.removeEventListener('beforeunload', flushDrafts)
  document.removeEventListener('pointerdown', onDocPointerDown)
  flushDrafts()
})
defineExpose({ insertText, setQuote, uploadFiles })
</script>

<template>
  <div ref="rootRef" class="px-3 sm:px-6 pt-1 pb-[max(12px,env(safe-area-inset-bottom))] sm:pb-5 bg-white shrink-0 relative" @dragenter="onDragEnter" @dragover="onDragOver" @dragleave="onDragLeave" @drop="onDrop">
    <div v-if="isDragOver" class="pointer-events-none absolute inset-1 z-20 rounded-[22px] border-2 border-dashed border-[#3370FF]/50 bg-[#EFF4FF]/90 flex items-center justify-center text-sm font-medium text-[#3370FF]">{{ $t('chat.0122') }}</div>
    <div class="w-full max-w-[780px] mx-auto relative">
      <div v-if="mentionOpen" data-testid="mention-dropdown" class="absolute bottom-full mb-2 left-0 right-0 sm:right-auto sm:w-72 rounded-2xl bg-white/95 backdrop-blur border border-[#E4E4E8] shadow-[0_10px_30px_rgba(0,0,0,0.08)] p-1 z-30 text-xs animate-popover">
        <div class="px-2.5 py-1.5 text-[11px] font-medium text-[#8A8A93]">{{ $t('chat.0123') }}</div>
        <button v-for="(member, idx) in mentionCandidates" :key="member.handle" type="button" class="w-full px-2.5 py-2 rounded-xl pressable flex items-center gap-2 text-left" :class="[idx === mentionIndex ? 'bg-[#F1F1F3]' : 'hover:bg-[#F7F7F8]', member.unavailable ? 'opacity-60' : '']" @mouseenter="mentionIndex = idx" @click="chooseMention(member)">
          <span class="relative w-5 h-5 rounded-full bg-[#18181B] text-white text-[10px] flex items-center justify-center shrink-0">
            {{ member.handle.slice(0, 2).toUpperCase() }}
            <span v-if="member.dotClass" class="absolute -right-0.5 -bottom-0.5 w-2 h-2 rounded-full ring-2 ring-white" :class="member.dotClass" />
          </span>
          <span class="font-medium text-[#111113] truncate max-w-[96px] shrink-0">{{ member.display_name || member.handle }}</span>
          <span class="text-[10px] text-[#8A8A93] truncate">@{{ member.handle }}</span>
          <span v-if="member.roleLabel" class="px-1.5 py-0.5 rounded text-[9px] shrink-0" :class="member.roleLabel === $t('chat.0124') ? 'bg-[#EFF4FF] text-[#3370FF] font-medium' : 'bg-[#F4F4F5] text-[#71717A]'">{{ member.roleLabel }}</span>
          <span v-if="member.unavailable" class="ml-auto text-[10px] text-[#8A8A93] truncate max-w-[84px] shrink-0">{{ member.statusLabel }}</span>
        </button>
        <div v-if="!mentionCandidates.length" class="px-2.5 py-2 text-[11px] text-[#8A8A93]">{{ $t('chat.0125') }}</div>
        <div class="border-t border-[#ECECEF] px-2.5 py-1.5 text-[10.5px] leading-snug text-[#8A8A93]">{{ $t('chat.0255') }}</div>
      </div>

      <div v-if="slashOpen" data-testid="slash-dropdown" class="absolute bottom-full mb-2 left-0 right-0 sm:right-auto sm:w-72 rounded-2xl bg-white/95 backdrop-blur border border-[#E4E4E8] shadow-[0_10px_30px_rgba(0,0,0,0.08)] p-1 z-30 text-xs animate-popover">
        <div class="px-2.5 py-1.5 text-[11px] font-medium text-[#8A8A93]">{{ $t('chat.0126') }}</div>
        <button v-for="(item, idx) in slashCandidates" :key="item.cmd" type="button" class="w-full px-2.5 py-2 rounded-xl pressable text-left" :class="idx === slashIndex ? 'bg-[#F1F1F3]' : 'hover:bg-[#F7F7F8]'" @mouseenter="slashIndex = idx" @click="runSlash(item)">
          <div class="font-medium text-[#111113]">{{ item.cmd }} · {{ item.label }}</div>
          <div class="text-[11px] text-[#8A8A93]">{{ item.desc }}</div>
        </button>
        <div v-if="!slashCandidates.length" class="px-2.5 py-2 text-[11px] text-[#8A8A93]">{{ $t('chat.0127') }}</div>
      </div>

      <div class="rounded-[22px] border border-[#E5E5EA] bg-[#F5F5F7] focus-within:bg-white focus-within:border-[#C7C7D1] focus-within:shadow-[0_6px_22px_rgba(0,0,0,0.06)] transition-[background-color,border-color,box-shadow] overflow-hidden">
        <ComposerRecordingBanner :state="dictation.state" :seconds="dictation.seconds" @cancel="cancelDictation" />
        <ComposerAttachmentStrip :attachments="pendingAttachments" :uploading="uploading" @remove="pendingAttachments.splice($event, 1)" />
        <textarea ref="inputRef" v-model="draft" rows="1" :placeholder="channel ? $t('chat.0128', { 0: channel.name }) : $t('chat.0129')" class="w-full min-h-[42px] sm:min-h-[48px] max-h-[120px] sm:max-h-[136px] px-4 pt-3 pb-1 resize-none text-[16px] sm:text-[14px] text-[#111113] placeholder:text-[#8A8A93] focus:outline-none leading-relaxed bg-transparent overflow-y-auto feishu-scroll" @keydown="onKeydown" @paste="onPaste" @focus="mentionOpen = props.channel?.channel_type === 'group' && mentionMatch !== null" />
        <input ref="fileInputRef" type="file" accept="image/*,video/mp4,video/webm,video/quicktime,audio/*,.pdf,.txt,.md,.csv,.json,.zip,.docx,.xlsx,.pptx" multiple class="hidden" @change="fileInputRef?.files && uploadFiles(fileInputRef.files)" />
        <ComposerToolbar ref="toolbarRef" :channel-id="channel?.id ?? 0" :agent-id="dictationAgentId" :group="channel?.channel_type === 'group'" :can-send="canSend" :uploading="uploading" :sending="sending" @more="toolSheetOpen = true" @action="onToolAction" @insert="insertText" @transcribed="onDictated" @dictation-state="onDictationState" @error="emit('toast', { text: $event, tone: 'error' })" @send="submitMessage" />
      </div>
    </div>
    <ComposerToolSheet :open="toolSheetOpen" :is-group="props.channel?.channel_type === 'group'" @close="toolSheetOpen = false" @action="onToolAction" />
  </div>
</template>
