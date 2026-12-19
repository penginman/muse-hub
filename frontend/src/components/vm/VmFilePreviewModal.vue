<script setup lang="ts">import { t as i18nText } from '@/i18n'

import { computed, ref, watch } from 'vue'
import { confirmDialog } from '@/composables/useConfirm'
import { useOverlayLayer } from '@/components/layout/overlayLayer'
import {
  AlertTriangle, Download, Eye, FileText, Film, Image as ImageIcon, Loader2, Pencil, Save, X,
} from 'lucide-vue-next'
import { workspaceApi } from '@/api/workspace'
import { ensureDownloadTicket } from '@/api/downloadTicket'
import { classifyVmFile, formatBytes, isPreviewableText, workspaceExtApi, type VmTextFilePayload } from '@/api/workspaceExt'
import { getVmFileCache, setVmFileCache } from './vmFileCache'
import type { AgentOut, VmFileEntry } from '@/types/muse'

const props = defineProps<{ agent: AgentOut | null; entry: VmFileEntry | null }>()
const emit = defineEmits<{
  (e: 'close'): void
  (e: 'toast', payload: { text: string; tone: 'info' | 'success' | 'error' }): void
  (e: 'saved', path: string): void
}>()
const dialogRoot = ref<HTMLElement | null>(null)
useOverlayLayer({ isOpen: () => Boolean(props.entry), root: () => dialogRoot.value, dismiss: () => { void close() } })

const loading = ref(false)
const saving = ref(false)
const error = ref('')
const text = ref('')
const original = ref('')
const size = ref(0)
const isBinary = ref(false)
const truncated = ref(false)
const mode = ref<'view' | 'edit'>('view')
let loadSeq = 0

const kind = computed(() => (props.entry ? classifyVmFile(props.entry) : 'other'))
const isText = computed(() => isPreviewableText(kind.value))
const dirty = computed(() => text.value !== original.value)
const downloadUrl = computed(() =>
  props.agent && props.entry ? workspaceApi.downloadVmFileUrl(props.agent.id, props.entry.path) : '',
)

function failText(err: unknown, fallback: string): string {
  return err instanceof Error && err.message ? err.message : fallback
}

function applyPayload(payload: VmTextFilePayload) {
  text.value = payload.content
  original.value = payload.content
  size.value = payload.size
  isBinary.value = payload.is_binary
  truncated.value = payload.truncated
}

async function load(): Promise<void> {
  const agent = props.agent
  const entry = props.entry
  const seq = ++loadSeq
  error.value = ''
  loading.value = false
  saving.value = false
  text.value = ''
  original.value = ''
  size.value = entry?.size ?? 0
  isBinary.value = false
  truncated.value = false
  mode.value = 'view'
  if (!agent || !entry || !isText.value) return
  const cached = getVmFileCache(agent.id, entry.path)
  if (cached) {
    applyPayload(cached)
    return
  }
  loading.value = true
  try {
    const payload = await workspaceExtApi.readFile(agent.id, entry.path)
    if (seq !== loadSeq) return
    setVmFileCache(agent.id, entry.path, payload)
    applyPayload(payload)
  } catch (err) {
    if (seq !== loadSeq) return
    error.value = failText(err, i18nText("vm.0085"))
  } finally {
    if (seq === loadSeq) loading.value = false
  }
}

async function save(): Promise<void> {
  if (!props.agent || !props.entry || saving.value) return
  const agentId = props.agent.id
  const path = props.entry.path
  const content = text.value
  saving.value = true
  error.value = ''
  try {
    const result = await workspaceExtApi.writeFile(agentId, path, content)
    if (props.agent?.id !== agentId || props.entry?.path !== path) return
    original.value = content
    size.value = result.size
    mode.value = 'view'
    setVmFileCache(agentId, path, {
      agent_id: agentId, path, size: result.size, is_binary: false, content, truncated: truncated.value,
    })
    emit('toast', { text: i18nText("vm.0086", { 0: props.entry.name }), tone: 'success' })
    emit('saved', path)
  } catch (err) {
    if (props.agent?.id !== agentId || props.entry?.path !== path) return
    error.value = failText(err, i18nText("vm.0087"))
  } finally {
    if (props.agent?.id === agentId && props.entry?.path === path) saving.value = false
  }
}

async function close(): Promise<void> {
  if (saving.value) return
  if (dirty.value && !await confirmDialog(i18nText("vm.0088"))) return
  emit('close')
}

watch([() => props.agent?.id, () => props.entry?.path], () => { void load() }, { immediate: true })
</script>

<template>
  <Teleport to="body">
    <div
      v-if="entry"
      ref="dialogRoot" role="dialog" aria-modal="true" :aria-label="$t('common.8533')"
      class="fixed inset-0 z-[60] flex items-center justify-center bg-black/40 p-3 backdrop-blur-[2px] animate-fade"
      @click.self="close"
    >
      <div class="flex h-[86vh] w-full max-w-[980px] flex-col overflow-hidden rounded-2xl border border-[#EAEAEF] bg-white shadow-2xl dark:border-white/10 dark:bg-[#111113] animate-popover">
        <header class="flex items-center gap-3 border-b border-[#EAEAEF] px-4 py-3 dark:border-white/10">
          <div class="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-[#F4F4F6] text-[#18181B] dark:bg-[#18181B]/15 dark:text-[#D4D4D8]">
            <ImageIcon v-if="kind === 'image'" class="h-4 w-4" />
            <Film v-else-if="kind === 'video'" class="h-4 w-4" />
            <FileText v-else class="h-4 w-4" />
          </div>
          <div class="min-w-0 flex-1">
            <p class="truncate text-[13px] font-semibold text-[#111113] dark:text-[#E4E4E7]" :title="entry.name">{{ entry.name }}</p>
            <p class="break-all text-[11px] text-[#8A8A93] dark:text-[#8A8A93]">{{ entry.path }} · {{ formatBytes(size) }}</p>
          </div>
          <a
            :href="downloadUrl"
            @mouseenter="ensureDownloadTicket" @focus="ensureDownloadTicket" @pointerdown="ensureDownloadTicket"
            class="inline-flex items-center gap-1 rounded-lg bg-[#F4F4F6] px-2.5 py-1.5 text-[11px] font-medium text-[#18181B] hover:bg-[#E4E4E8] dark:bg-[#18181B]/15 dark:text-[#D4D4D8] dark:hover:bg-[#18181B]/25"
            download
          >
            <Download class="h-3.5 w-3.5" />{{ $t('agents.0369') }}</a>
          <button
            type="button"
            class="rounded-lg p-1.5 text-[#8A8A93] hover:bg-[#F4F4F5] hover:text-[#111113] dark:text-[#8A8A93] dark:hover:bg-white/10 dark:hover:text-white"
            :title="$t('vm.0037')"
            @click="close"
           :aria-label="$t('vm.0037')">
            <X class="h-4 w-4" />
          </button>
        </header>

        <div class="relative flex-1 overflow-auto bg-[#FAFAFB] p-4 dark:bg-[#141416]">
          <div v-if="loading" class="flex h-full items-center justify-center gap-2 text-[12px] text-[#52525B] dark:text-[#8A8A93]">
            <Loader2 class="h-4 w-4 animate-spin" />{{ $t('vm.0089') }}</div>
          <div v-else-if="error" class="flex h-full flex-col items-center justify-center gap-2 text-center">
            <AlertTriangle class="h-6 w-6 text-[#B42318]" />
            <p class="text-[12px] text-[#B42318]">{{ error }}</p>
          </div>
          <div v-else-if="kind === 'image'" class="flex h-full items-center justify-center">
            <img :src="downloadUrl" :alt="entry.name" class="max-h-full max-w-full rounded-lg object-contain shadow" />
          </div>
          <div v-else-if="kind === 'video'" class="flex h-full items-center justify-center">
            <video :src="downloadUrl" controls class="max-h-full max-w-full rounded-lg shadow" />
          </div>
          <div v-else-if="isText && !isBinary" class="flex h-full flex-col gap-2">
            <div v-if="truncated" class="flex flex-wrap items-center gap-2 rounded-lg bg-[#FFFBEB] px-3 py-2 text-[11px] text-[#B45309] dark:bg-[#B45309]/15 dark:text-[#B45309]">
              <span>{{ $t('vm.0090') }}</span>
              <a :href="downloadUrl" download @mouseenter="ensureDownloadTicket" @focus="ensureDownloadTicket" @pointerdown="ensureDownloadTicket" class="inline-flex items-center gap-1 font-medium underline underline-offset-2">
                <Download class="h-3 w-3" />{{ $t('vm.0091') }}</a>
            </div>
            <textarea
              v-if="mode === 'edit'"
              v-model="text"
              spellcheck="false"
              class="h-full min-h-[240px] w-full resize-none rounded-xl border border-[#EAEAEF] bg-white p-3 font-mono text-[13px] leading-relaxed text-[#111113] outline-none focus:border-[#18181B] dark:border-white/10 dark:bg-[#111113] dark:text-[#E4E4E7]"
            />
            <pre
              v-else
              class="m-0 h-full min-h-[240px] overflow-auto whitespace-pre-wrap break-words rounded-xl border border-[#EAEAEF] bg-white p-3 font-mono text-[13px] leading-relaxed text-[#111113] dark:border-white/10 dark:bg-[#111113] dark:text-[#E4E4E7]"
            >{{ text || $t('vm.0092') }}</pre>
          </div>
          <div v-else class="flex h-full flex-col items-center justify-center gap-2 text-center">
            <FileText class="h-7 w-7 text-[#8A8A93]" />
            <p class="text-[12px] text-[#52525B] dark:text-[#8A8A93]">
              {{ isBinary ? $t('vm.0093', { 0: formatBytes(size) }) : $t('vm.0094') }}
            </p>
            <a :href="downloadUrl" @mouseenter="ensureDownloadTicket" @focus="ensureDownloadTicket" @pointerdown="ensureDownloadTicket" class="inline-flex items-center gap-1 rounded-lg bg-[#18181B] px-3 py-1.5 text-[12px] font-medium text-white" download>
              <Download class="h-3.5 w-3.5" />{{ $t('vm.0095') }}{{ formatBytes(size) }}）
            </a>
          </div>
        </div>

        <footer
          v-if="isText && !isBinary && !loading && !error"
          class="flex items-center gap-2 border-t border-[#EAEAEF] px-4 py-2.5 dark:border-white/10"
        >
          <span class="text-[11px] text-[#8A8A93] dark:text-[#8A8A93]">{{ text.length }}{{ $t('vm.0096') }}</span>
          <span v-if="dirty" class="text-[11px] text-[#B45309] dark:text-[#B45309]">{{ $t('agents.0377') }}</span>
          <span class="flex-1" />
          <button
            v-if="mode === 'view'"
            type="button"
            class="inline-flex items-center gap-1 rounded-lg border border-[#EAEAEF] px-3 py-1.5 text-[12px] text-[#111113] hover:border-[#18181B] hover:text-[#18181B] dark:border-white/15 dark:text-[#E4E4E7]"
            @click="mode = 'edit'"
          >
            <Pencil class="h-3.5 w-3.5" />{{ $t('vm.0066') }}</button>
          <button
            v-else
            type="button"
            class="inline-flex items-center gap-1 rounded-lg border border-[#EAEAEF] px-3 py-1.5 text-[12px] text-[#111113] hover:border-[#18181B] hover:text-[#18181B] dark:border-white/15 dark:text-[#E4E4E7]"
            @click="mode = 'view'"
          >
            <Eye class="h-3.5 w-3.5" />{{ $t('vm.0097') }}</button>
          <button
            type="button"
            class="inline-flex items-center gap-1 rounded-lg bg-[#18181B] px-3 py-1.5 text-[12px] font-medium text-white hover:bg-[#2A2A2E] disabled:cursor-not-allowed disabled:opacity-50"
            :disabled="saving || !dirty"
            @click="save"
          >
            <Loader2 v-if="saving" class="h-3.5 w-3.5 animate-spin" />
            <Save v-else class="h-3.5 w-3.5" />{{ $t('agents.0178') }}</button>
        </footer>
      </div>
    </div>
  </Teleport>
</template>
