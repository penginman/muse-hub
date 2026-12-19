<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { AlertTriangle, Brain, CheckCircle2, Download, FileText, Image as ImageIcon, Loader2, LocateFixed, Lock, Paperclip, RefreshCw } from 'lucide-vue-next'
import { channelApi } from '@/api/channels'
import { ApiError } from '@/api/client'
import { ensureDownloadTicket, withDownloadTicket } from '@/api/downloadTicket'
import { t as i18nText } from '@/i18n'
import type { MessageAttachment, MessageOut, SharedWorkspaceFile, SharedWorkspaceOut } from '@/types/muse'
import { parseUtcIso } from '@/utils/chatTime'

const props = defineProps<{ channelId: number | null; messages?: MessageOut[] }>()
const emit = defineEmits<{
  (e: 'previewImage', url: string): void
  (e: 'jumpMessage', msgId: number): void
}>()

const loading = ref(false)
const loadError = ref('')
const workspace = ref<SharedWorkspaceOut | null>(null)
const selectedName = ref('')
let loadSeq = 0

const MEMORY_FILE_NAMES = ['README.md', 'RULES.md', 'MEMORY.md', 'STATUS.md', 'decisions.md']
const files = computed(() => workspace.value?.files ?? [])
const memoryFiles = computed(() =>
  MEMORY_FILE_NAMES
    .map((name) => files.value.find((file) => file.name === name))
    .filter((file): file is SharedWorkspaceFile => Boolean(file)),
)
const ordinaryApiFiles = computed(() => files.value.filter((file) => !MEMORY_FILE_NAMES.includes(file.name)))
interface AttachmentItem { att: MessageAttachment; msgId: number; sender: string; createdAt: string }
const attachments = computed<AttachmentItem[]>(() => {
  const out: AttachmentItem[] = []
  const messages = props.messages ?? []
  for (let i = messages.length - 1; i >= 0; i -= 1) {
    for (const att of messages[i].meta?.attachments || []) {
      out.push({ att, msgId: messages[i].id, sender: messages[i].sender_name, createdAt: messages[i].created_at })
    }
  }
  return out
})
const sync = computed(() => workspace.value?.sync ?? null)
const selectedFile = computed(() => files.value.find((file) => file.name === selectedName.value) ?? memoryFiles.value[0] ?? files.value[0] ?? null)
const selectedIsMemoryFile = computed(() => Boolean(selectedFile.value && MEMORY_FILE_NAMES.includes(selectedFile.value.name)))

const syncStatusKey = computed(() => (sync.value?.status || '').trim().toLowerCase())
const syncFailed = computed(() =>
  Boolean(sync.value?.error)
  || ['error', 'failed', 'failure'].some((key) => syncStatusKey.value.includes(key)),
)
const syncLabel = computed(() => {
  if (syncFailed.value) return i18nText('layout.0083')
  if (['ok', 'success', 'synced', 'idle', 'done'].includes(syncStatusKey.value)) return i18nText('layout.0081')
  if (['syncing', 'pending', 'running', 'in_progress'].includes(syncStatusKey.value)) return i18nText('layout.0082')
  if (!syncStatusKey.value || ['never', 'unknown', 'none'].includes(syncStatusKey.value)) return i18nText('layout.0080')
  return sync.value?.status || i18nText('layout.0080')
})

function formatTimestamp(value: string | null | undefined): string {
  if (!value) return i18nText('layout.0080')
  const date = parseUtcIso(value)
  if (!date) return value
  const pad = (part: number) => String(part).padStart(2, '0')
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`
}

async function loadWorkspace() {
  const channelId = props.channelId
  const seq = ++loadSeq
  workspace.value = null
  selectedName.value = ''
  loadError.value = ''
  if (!channelId) return
  loading.value = true
  try {
    const payload = await channelApi.sharedWorkspace(channelId)
    if (seq !== loadSeq || props.channelId !== channelId) return
    workspace.value = payload
    selectedName.value = MEMORY_FILE_NAMES.find((name) => payload.files.some((file) => file.name === name)) ?? payload.files[0]?.name ?? ''
  } catch (err) {
    if (seq !== loadSeq || props.channelId !== channelId) return
    loadError.value = err instanceof ApiError ? err.message : i18nText('layout.0084')
  } finally {
    if (seq === loadSeq) loading.value = false
  }
}

function mediaSrc(att: MessageAttachment): string {
  return withDownloadTicket(att.url)
}

function formatSize(bytes?: number): string {
  if (!bytes) return ''
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
}

watch(() => props.channelId, () => { void loadWorkspace() }, { immediate: true })
</script>

<template>
  <div class="flex-1 overflow-y-auto feishu-scroll p-3 space-y-3 text-xs">
    <div class="flex items-center justify-between gap-2">
      <span class="font-semibold text-[#111113]">{{ $t('layout.0077') }}</span>
      <button
        type="button"
        class="min-h-10 sm:min-h-0 inline-flex items-center gap-1 rounded-lg border border-[#EAEAEF] bg-white px-2 py-1 text-[11px] text-[#52525B] hover:bg-[#F4F4F5] disabled:cursor-not-allowed disabled:opacity-50"
        :disabled="loading || !channelId"
        @click="loadWorkspace"
      >
        <Loader2 v-if="loading" class="h-3.5 w-3.5 animate-spin" />
        <RefreshCw v-else class="h-3.5 w-3.5" />
        {{ $t('agents.0162') }}
      </button>
    </div>

    <div v-if="!channelId" class="rounded-xl border border-[#EAEAEF] bg-white p-4 text-center text-[#8A8A93]">
      {{ $t('layout.0089') }}
    </div>

    <div v-else-if="loading && !workspace" class="flex items-center justify-center gap-2 rounded-xl border border-[#EAEAEF] bg-white p-6 text-[#8A8A93]">
      <Loader2 class="h-4 w-4 animate-spin" />
      {{ $t('common.0028') }}
    </div>

    <div
      v-else-if="loadError"
      role="alert"
      class="space-y-2 rounded-xl border border-[#B42318]/40 bg-[#FEF2F2] p-3 text-[#B42318] dark:border-[#B42318]/30 dark:bg-[#B42318]/15 dark:text-[#FCA5A5]"
    >
      <div class="flex items-center gap-1.5 font-semibold">
        <AlertTriangle class="h-4 w-4 shrink-0" />
        {{ $t('layout.0084') }}
      </div>
      <p class="whitespace-pre-wrap break-words leading-relaxed">{{ loadError }}</p>
      <button
        type="button"
        class="min-h-10 sm:min-h-0 rounded-lg border border-[#B42318]/40 px-2 py-1 text-[11px] font-medium dark:border-[#FCA5A5]/40"
        @click="loadWorkspace"
      >
        {{ $t('layout.0090') }}
      </button>
    </div>

    <template v-else-if="workspace">
      <div
        v-if="syncFailed"
        role="alert"
        class="space-y-1 rounded-xl border border-[#B42318]/40 bg-[#FEF2F2] p-3 text-[#B42318] dark:border-[#B42318]/30 dark:bg-[#B42318]/15 dark:text-[#FCA5A5]"
      >
        <div class="flex items-center gap-1.5 font-semibold">
          <AlertTriangle class="h-4 w-4 shrink-0" />
          {{ $t('layout.0083') }}
        </div>
        <p v-if="sync?.error" class="whitespace-pre-wrap break-words leading-relaxed">{{ sync.error }}</p>
      </div>

      <div class="space-y-1.5 rounded-xl border border-[#EAEAEF] bg-white p-3">
        <div class="flex items-center justify-between gap-2">
          <span class="text-[#8A8A93]">{{ $t('layout.0078') }}</span>
          <span
            class="inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-medium"
            :class="syncFailed
              ? 'bg-[#FEF2F2] text-[#B42318] dark:bg-[#B42318]/15 dark:text-[#FCA5A5]'
              : 'bg-[#F0FDF4] text-[#166534] dark:bg-[#166534]/15 dark:text-[#86EFAC]'"
          >
            <AlertTriangle v-if="syncFailed" class="h-3.5 w-3.5" />
            <CheckCircle2 v-else class="h-3.5 w-3.5" />
            {{ syncLabel }}
          </span>
        </div>
        <div class="flex items-center justify-between gap-2">
          <span class="text-[#8A8A93]">{{ $t('layout.0079') }}</span>
          <span class="text-[#52525B]">{{ formatTimestamp(sync?.last_synced_at) }}</span>
        </div>
      </div>

      <section class="overflow-hidden rounded-xl border border-[#E7C873] bg-[#FFFBEB] dark:border-[#92400E]/50 dark:bg-[#92400E]/10">
        <div class="flex items-center gap-1.5 border-b border-[#E7C873]/60 px-3 py-2 dark:border-[#92400E]/40">
          <Brain class="h-4 w-4 shrink-0 text-[#92400E] dark:text-[#FCD34D]" />
          <span class="font-semibold text-[#111113]">{{ $t('layout.0091') }}</span>
          <span class="rounded-full bg-[#FEF3C7] px-1.5 py-0.5 text-[10px] font-medium text-[#92400E] dark:bg-[#92400E]/30 dark:text-[#FCD34D]">{{ $t('layout.0092') }}</span>
          <span class="ml-auto inline-flex items-center gap-0.5 text-[10px] text-[#92400E] dark:text-[#FCD34D]">
            <Lock class="h-3 w-3" />{{ $t('layout.0093') }}
          </span>
        </div>
        <div v-if="!memoryFiles.length" class="p-4 text-center text-[#8A8A93]">{{ $t('layout.0085') }}</div>
        <button
          v-for="file in memoryFiles"
          :key="file.name"
          type="button"
          class="flex w-full items-center gap-2 px-3 py-2.5 text-left"
          :class="selectedFile?.name === file.name ? 'bg-[#FEF3C7] dark:bg-[#92400E]/25' : 'hover:bg-[#FEF3C7]/60 dark:hover:bg-[#92400E]/15'"
          @click="selectedName = file.name"
        >
          <Brain class="h-4 w-4 shrink-0 text-[#92400E] dark:text-[#FCD34D]" />
          <span class="min-w-0 flex-1">
            <span class="flex items-center gap-1.5">
              <span class="truncate font-medium text-[#111113]">{{ file.name }}</span>
              <span v-if="file.name === 'RULES.md'" class="shrink-0 rounded-full bg-[#FEF3C7] px-1.5 py-0.5 text-[10px] font-medium text-[#92400E] dark:bg-[#92400E]/30 dark:text-[#FCD34D]">{{ $t('layout.0159') }}</span>
            </span>
            <span v-if="file.updated_at" class="block truncate text-[10px] text-[#8A8A93]">
              {{ $t('layout.0087', { 0: formatTimestamp(file.updated_at) }) }}
            </span>
          </span>
          <Lock class="h-3.5 w-3.5 shrink-0 text-[#92400E] dark:text-[#FCD34D]" />
        </button>
      </section>

      <section class="overflow-hidden rounded-xl border border-[#EAEAEF] bg-white">
        <div class="flex items-center gap-1.5 border-b border-[#EAEAEF] px-3 py-2">
          <Paperclip class="h-4 w-4 shrink-0 text-[#52525B]" />
          <span class="font-semibold text-[#111113]">{{ $t('layout.0094') }}</span>
          <span class="text-[10px] text-[#8A8A93]">{{ ordinaryApiFiles.length + attachments.length }}</span>
        </div>
        <div v-if="!ordinaryApiFiles.length && !attachments.length" class="p-4 text-center text-[#8A8A93]">{{ $t('layout.0095') }}</div>
        <button
          v-for="file in ordinaryApiFiles"
          :key="file.name"
          type="button"
          class="flex w-full items-center gap-2 px-3 py-2.5 text-left"
          :class="selectedFile?.name === file.name ? 'bg-[#F1F1F3]' : 'hover:bg-[#F7F7F8]'"
          @click="selectedName = file.name"
        >
          <FileText class="h-4 w-4 shrink-0 text-[#52525B]" />
          <span class="min-w-0 flex-1">
            <span class="block truncate font-medium text-[#111113]">{{ file.name }}</span>
            <span v-if="file.updated_at" class="block truncate text-[10px] text-[#8A8A93]">
              {{ $t('layout.0087', { 0: formatTimestamp(file.updated_at) }) }}
            </span>
          </span>
        </button>
        <div
          v-for="(item, idx) in attachments"
          :key="`${item.msgId}-${item.att.file_id}-${idx}`"
          class="flex items-center gap-2 px-3 py-2.5"
        >
          <ImageIcon v-if="item.att.kind === 'image'" class="h-4 w-4 shrink-0 text-[#52525B]" />
          <FileText v-else class="h-4 w-4 shrink-0 text-[#52525B]" />
          <span class="min-w-0 flex-1">
            <span class="block truncate font-medium text-[#111113]" :title="item.att.filename">{{ item.att.filename }}</span>
            <span class="block truncate text-[10px] text-[#8A8A93]">
              {{ item.sender }} · {{ formatTimestamp(item.createdAt) }}<template v-if="item.att.size"> · {{ formatSize(item.att.size) }}</template>
            </span>
          </span>
          <button
            v-if="item.att.kind === 'image'"
            type="button"
            class="flex h-10 w-10 shrink-0 items-center justify-center rounded-lg text-[#52525B] hover:bg-[#F4F4F5] hover:text-[#111113] sm:h-7 sm:w-7"
            :title="item.att.filename"
            :aria-label="item.att.filename"
            @click="emit('previewImage', mediaSrc(item.att))"
          >
            <ImageIcon class="h-3.5 w-3.5" />
          </button>
          <button
            type="button"
            class="flex h-10 w-10 shrink-0 items-center justify-center rounded-lg text-[#52525B] hover:bg-[#F4F4F5] hover:text-[#111113] sm:h-7 sm:w-7"
            :title="$t('common.0851')"
            :aria-label="$t('common.0851')"
            @click="emit('jumpMessage', item.msgId)"
          >
            <LocateFixed class="h-3.5 w-3.5" />
          </button>
          <a
            :href="mediaSrc(item.att)"
            :download="item.att.filename" @mouseenter="ensureDownloadTicket" @focus="ensureDownloadTicket" @pointerdown="ensureDownloadTicket"
            target="_blank"
            rel="noopener"
            class="flex h-10 w-10 shrink-0 items-center justify-center rounded-lg text-[#52525B] hover:bg-[#F4F4F5] hover:text-[#111113] sm:h-7 sm:w-7"
            :title="$t('common.0889')"
            :aria-label="$t('common.0889')"
          >
            <Download class="h-3.5 w-3.5" />
          </a>
        </div>
      </section>

      <div class="rounded-xl border border-[#EAEAEF] bg-white p-3">
        <template v-if="selectedFile">
          <div class="mb-2 flex items-center justify-between gap-2">
            <span class="flex min-w-0 items-center gap-1.5">
              <Brain v-if="selectedIsMemoryFile" class="h-4 w-4 shrink-0 text-[#92400E] dark:text-[#FCD34D]" />
              <span class="truncate font-semibold text-[#111113]">{{ selectedFile.name }}</span>
              <span v-if="selectedIsMemoryFile" class="inline-flex shrink-0 items-center gap-0.5 rounded-full bg-[#FEF3C7] px-1.5 py-0.5 text-[10px] font-medium text-[#92400E] dark:bg-[#92400E]/30 dark:text-[#FCD34D]">
                <Lock class="h-3 w-3" />{{ $t('layout.0092') }} · {{ $t('layout.0093') }}
              </span>
            </span>
            <span v-if="selectedFile.updated_at" class="shrink-0 text-[10px] text-[#8A8A93]">
              {{ $t('layout.0087', { 0: formatTimestamp(selectedFile.updated_at) }) }}
            </span>
          </div>
          <pre
            v-if="selectedFile.content"
            class="max-h-[50dvh] overflow-auto whitespace-pre-wrap break-words rounded-lg bg-[#FAFAFB] p-2.5 font-mono text-[11px] leading-relaxed text-[#111113] feishu-scroll"
          >{{ selectedFile.content }}</pre>
          <div v-else class="py-4 text-center text-[#8A8A93]">{{ $t('layout.0086') }}</div>
        </template>
        <div v-else class="py-4 text-center text-[#8A8A93]">{{ $t('layout.0088') }}</div>
      </div>
    </template>
  </div>
</template>
