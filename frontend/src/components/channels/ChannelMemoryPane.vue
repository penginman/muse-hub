<script setup lang="ts">import { t as i18nText } from '@/i18n'

import { computed, ref } from 'vue'
import { Pin, Trash2, Sparkles, ChevronDown, ChevronRight, Layers, Pencil, RefreshCw, History, Check, X } from 'lucide-vue-next'
import { channelApi } from '@/api/channels'
import { ApiError } from '@/api/client'
import type { AgentOut, ContextBundleOut, ContextItemOut } from '@/types/muse'

const props = defineProps<{ channelId: number | null; contextBundle: ContextBundleOut | null; agents: AgentOut[] }>()

const emit = defineEmits<{
  (e: 'pinContext', payload: { content: string; kind: 'decision' | 'fact' }): void
  (e: 'deleteContext', itemId: number): void
  (e: 'refreshContext'): void
  (e: 'toast', payload: { text: string; tone: 'info' | 'success' | 'error' }): void
}>()

const pinContent = ref('')
const pinKind = ref<'decision' | 'fact'>('decision')
const summaryExpanded = ref(false)
const summarizing = ref(false)
const historyOpen = ref(false)
const historyItems = ref<ContextItemOut[]>([])
const editingId = ref<number | null>(null)
const editText = ref('')
const editKind = ref<'decision' | 'fact'>('decision')
const expandedIds = ref<number[]>([])
const savingEdit = ref(false)
const deletingId = ref<number | null>(null)
const pinning = ref(false)

const pinnedItems = computed(() => (props.contextBundle?.tier1 || []).filter((item) => item.kind !== 'thread_summary'))

function toggleExpanded(id: number) {
  expandedIds.value = expandedIds.value.includes(id)
    ? expandedIds.value.filter((x) => x !== id)
    : [...expandedIds.value, id]
}

function startEdit(item: ContextItemOut) {
  editingId.value = item.id
  editText.value = item.content
  editKind.value = item.kind === 'fact' ? 'fact' : 'decision'
}

async function saveEdit() {
  if (!props.channelId || !editingId.value || !editText.value.trim() || savingEdit.value) return
  savingEdit.value = true
  try {
    await channelApi.updateContext(props.channelId, editingId.value, { content: editText.value.trim(), kind: editKind.value })
    editingId.value = null
    emit('toast', { text: i18nText("chat.0011"), tone: 'success' })
    emit('refreshContext')
  } catch (err) {
    emit('toast', { text: err instanceof ApiError ? err.message : i18nText("chat.0012"), tone: 'error' })
  } finally {
    savingEdit.value = false
  }
}

async function runSummarize() {
  if (!props.channelId || summarizing.value) return
  summarizing.value = true
  try {
    await channelApi.summarizeContext(props.channelId)
    summaryExpanded.value = true
    emit('toast', { text: i18nText("chat.0013"), tone: 'success' })
    emit('refreshContext')
  } catch (err) {
    emit('toast', { text: err instanceof ApiError ? err.message : i18nText("chat.0014"), tone: 'error' })
  } finally {
    summarizing.value = false
  }
}

async function toggleHistory() {
  historyOpen.value = !historyOpen.value
  if (historyOpen.value && props.channelId) {
    try { historyItems.value = (await channelApi.contextHistory(props.channelId)).items || [] } catch { historyItems.value = [] }
  }
}

function submitPin() {
  const val = pinContent.value.trim()
  if (!val || pinning.value) return
  pinning.value = true
  emit('pinContext', { content: val, kind: pinKind.value })
  pinContent.value = ''
  window.setTimeout(() => { pinning.value = false }, 1000)
}

function deleteMemory(itemId: number) {
  if (deletingId.value !== null) return
  deletingId.value = itemId
  emit('deleteContext', itemId)
  window.setTimeout(() => { if (deletingId.value === itemId) deletingId.value = null }, 4000)
}

function kindLabel(kind: string): string {
  if (kind === 'decision') return i18nText("chat.0015")
  if (kind === 'fact') return i18nText("chat.0016")
  return kind
}
</script>

<template>
  <div class="flex-1 overflow-y-auto feishu-scroll p-3 space-y-3 text-xs">
    <div class="p-3 rounded-xl border border-[#EAEAEF] bg-[#FAFAFB] space-y-2">
      <div class="font-medium text-[#111113] flex items-center gap-1.5">
        <Pin class="w-3.5 h-3.5 text-[#52525B]" />{{ $t('chat.0017') }}</div>
      <textarea v-model="pinContent" rows="2" :placeholder="$t('chat.0241')" class="w-full p-2 rounded-lg border border-[#EAEAEF] bg-white focus:outline-none focus:border-[#18181B] resize-none text-[16px] sm:text-xs" />
      <div class="flex items-center justify-between gap-2">
        <select v-model="pinKind" class="min-h-10 border border-[#EAEAEF] rounded-lg px-2 bg-white text-[#111113]">
          <option value="decision">{{ $t('chat.0018') }}</option>
          <option value="fact">{{ $t('chat.0019') }}</option>
        </select>
        <button :disabled="!pinContent.trim() || pinning" class="min-h-10 px-3 rounded-lg bg-[#18181B] hover:bg-[#27272A] disabled:opacity-45 disabled:cursor-not-allowed text-white font-medium whitespace-nowrap" @click="submitPin">{{ pinning ? $t('agents.0177') : $t('chat.0020') }}</button>
      </div>
    </div>

    <div class="p-3 rounded-xl border border-[#EAEAEF] bg-white space-y-2">
      <div class="flex items-center justify-between">
        <span class="font-semibold text-[#111113]">{{ $t('chat.0021') }}</span>
        <span class="px-1.5 py-0.5 rounded bg-[#F4F4F5] text-[#52525B] text-[10px] font-medium">{{ pinnedItems.length }}{{ $t('agents.0428') }}</span>
      </div>
      <div v-if="pinnedItems.length === 0" class="py-3 text-center text-[#8A8A93] leading-relaxed">{{ $t('chat.0022') }}</div>
      <div v-for="item in pinnedItems" :key="item.id" class="p-2.5 rounded-lg bg-[#FAFAFB] space-y-1 group">
        <div class="flex items-center justify-between gap-2 text-[11px]">
          <div class="flex items-center gap-1.5">
            <span class="px-1.5 py-0.5 rounded bg-[#F4F4F5] text-[#52525B] font-medium">{{ kindLabel(item.kind) }}</span>
            <span class="text-[#8A8A93]">{{ item.trust === 'high' ? $t('chat.0023') : $t('chat.0024') }}</span>
          </div>
          <div class="flex items-center gap-0.5">
            <button :title="$t('common.0928')" class="w-10 h-10 sm:w-7 sm:h-7 flex items-center justify-center rounded-lg text-[#8A8A93] hover:text-[#111113] hover:bg-[#F4F4F5] transition" @click="startEdit(item)" :aria-label="$t('common.0928')"><Pencil class="w-3 h-3" /></button>
            <button :title="$t('common.0968')" :disabled="deletingId === item.id" class="w-10 h-10 sm:w-7 sm:h-7 flex items-center justify-center rounded-lg text-[#8A8A93] hover:text-[#DC2626] hover:bg-[#FEF2F2] transition disabled:opacity-50 disabled:cursor-not-allowed" @click="deleteMemory(item.id)" :aria-label="$t('common.0968')"><Trash2 class="w-3 h-3" /></button>
          </div>
        </div>
        <div v-if="editingId === item.id" class="space-y-1.5 pt-1">
          <textarea v-model="editText" rows="2" class="w-full p-1.5 rounded border border-[#18181B] bg-white text-xs resize-none focus:outline-none" />
          <div class="flex items-center justify-between gap-1.5">
            <select v-model="editKind" class="border border-[#EAEAEF] rounded px-1.5 py-0.5 bg-white text-[11px]"><option value="decision">{{ $t('chat.0015') }}</option><option value="fact">{{ $t('chat.0016') }}</option></select>
            <div class="flex gap-1">
              <button :disabled="savingEdit" class="px-2 py-0.5 rounded bg-[#18181B] text-white inline-flex items-center gap-0.5 disabled:opacity-50 disabled:cursor-not-allowed" @click="saveEdit"><Check class="w-3 h-3" />{{ savingEdit ? $t('agents.0177') : $t('agents.0178') }}</button>
              <button :title="$t('common.1009')" :aria-label="$t('common.1009')" class="px-1.5 py-0.5 rounded border border-[#EAEAEF] text-[#52525B]" @click="editingId = null"><X class="w-3 h-3" /></button>
            </div>
          </div>
        </div>
        <template v-else>
          <p class="text-[#111113] leading-relaxed whitespace-pre-wrap break-words" :class="!expandedIds.includes(item.id) && item.content.length > 160 ? 'line-clamp-4' : ''">{{ item.content }}</p>
          <button v-if="item.content.length > 160" type="button" class="min-h-10 text-[11px] text-[#52525B] underline underline-offset-2" @click="toggleExpanded(item.id)">{{ expandedIds.includes(item.id) ? $t('agents.0676') : $t('chat.0025') }}</button>
        </template>
      </div>
    </div>

    <div class="p-3 rounded-xl border border-[#EAEAEF] bg-white space-y-2">
      <div class="flex items-center justify-between gap-1.5">
        <button class="flex items-center gap-1 font-semibold text-[#111113] text-left" @click="summaryExpanded = !summaryExpanded">
          <ChevronDown v-if="summaryExpanded" class="w-3.5 h-3.5 text-[#8A8A93]" />
          <ChevronRight v-else class="w-3.5 h-3.5 text-[#8A8A93]" />
          <Sparkles class="w-3.5 h-3.5 text-[#52525B]" />
          <span>{{ $t('chat.0026') }}</span>
        </button>
        <div class="flex items-center gap-1 shrink-0">
          <button :title="$t('common.1051')" :disabled="summarizing" class="min-h-10 sm:min-h-0 px-1.5 py-0.5 rounded border border-[#EAEAEF] text-[#111113] hover:bg-[#F4F4F5] inline-flex items-center gap-0.5 text-[10px] disabled:opacity-50 disabled:cursor-not-allowed" @click="runSummarize">
            <RefreshCw class="w-2.5 h-2.5" :class="{ 'animate-spin': summarizing }" />{{ $t('chat.0027') }}</button>
          <button :title="$t('common.1094')" class="w-10 h-10 sm:w-7 sm:h-7 flex items-center justify-center rounded-lg text-[#52525B] hover:bg-[#F4F4F5]" @click="toggleHistory" :aria-label="$t('common.1094')"><History class="w-3 h-3" /></button>
          <button v-if="contextBundle?.summary" :title="$t('common.1138')" :disabled="deletingId === contextBundle.summary.id" class="w-10 h-10 sm:w-7 sm:h-7 flex items-center justify-center rounded-lg text-[#8A8A93] hover:text-[#DC2626] hover:bg-[#FEF2F2] disabled:opacity-50 disabled:cursor-not-allowed" @click="deleteMemory(contextBundle.summary!.id)" :aria-label="$t('common.1138')"><Trash2 class="w-3 h-3" /></button>
        </div>
      </div>
      <div v-if="!contextBundle?.summary" class="text-[11px] text-[#8A8A93]">{{ $t('chat.0028') }}</div>
      <div v-else-if="!summaryExpanded" class="space-y-1">
        <p class="text-[11px] text-[#52525B] line-clamp-2 cursor-pointer" @click="summaryExpanded = true">{{ contextBundle.summary.content }}</p>
        <button type="button" class="min-h-10 text-[11px] text-[#111113] underline underline-offset-2" @click="summaryExpanded = true">{{ $t('chat.0029') }}</button>
      </div>
      <p v-else class="text-[11px] text-[#52525B] leading-relaxed whitespace-pre-wrap break-words max-h-60 overflow-y-auto feishu-scroll bg-[#FAFAFB] p-2 rounded-lg border border-[#EAEAEF]">{{ contextBundle.summary.content }}</p>
      <div v-if="historyOpen && historyItems.length > 1" class="pt-1 border-t border-[#EAEAEF] space-y-1.5 max-h-40 overflow-y-auto feishu-scroll">
        <div class="text-[10px] text-[#8A8A93] font-medium">{{ $t('chat.0030') }}{{ historyItems.length }})</div>
        <div v-for="h in historyItems.slice(1)" :key="h.id" class="p-1.5 rounded bg-[#FAFAFB] border border-[#EAEAEF] text-[10px] text-[#52525B] whitespace-pre-wrap">{{ h.content }}</div>
      </div>
    </div>

    <div class="p-3 rounded-xl border border-[#EAEAEF] bg-[#FAFAFB] space-y-1">
      <div class="font-medium text-[#111113] flex items-center gap-1.5">
        <Layers class="w-3.5 h-3.5 text-[#52525B]" />{{ $t('chat.0031') }}</div>
      <p class="text-[11px] text-[#52525B] leading-relaxed">{{ $t('chat.0032') }}<b>{{ contextBundle?.tier3.length || 0 }}</b>{{ $t('chat.0033') }}</p>
    </div>
  </div>
</template>

