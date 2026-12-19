<script setup lang="ts">
import { computed, reactive } from 'vue'
import { Download, Film, ImageOff, Maximize2, Music, RotateCcw } from 'lucide-vue-next'
import { ensureDownloadTicket, refreshDownloadTicket, withDownloadTicket } from '@/api/downloadTicket'
import type { MessageAttachment } from '@/types/muse'

const props = defineProps<{ attachments: MessageAttachment[] }>()
const singleImage = computed(() => props.attachments.filter((a) => a.kind === 'image').length === 1)
const imgFailed = reactive<Record<string, boolean>>({})
const imgLoaded = reactive<Record<string, boolean>>({})
const videoFailed = reactive<Record<string, boolean>>({})
const retrySeq = reactive<Record<string, number>>({})

const emit = defineEmits<{
  (e: 'previewImage', url: string): void
  (e: 'previewVideo', payload: { url: string; filename: string }): void
}>()

function mediaSrc(att: MessageAttachment): string {
  return withDownloadTicket(att.url)
}

function formatSize(bytes?: number): string {
  if (!bytes) return ''
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
}

function extLabel(name: string): string {
  const idx = name.lastIndexOf('.')
  return idx > 0 ? name.slice(idx + 1, idx + 6).toUpperCase() : 'FILE'
}

function openVideo(att: MessageAttachment): void {
  emit('previewVideo', { url: mediaSrc(att), filename: att.filename })
}

function imgSrc(att: MessageAttachment): string {
  const base = mediaSrc(att)
  const n = retrySeq[att.file_id] ?? 0
  return n ? `${base}${base.includes('?') ? '&' : '?'}retry=${n}` : base
}

function failImage(att: MessageAttachment): void {
  imgFailed[att.file_id] = true
  imgLoaded[att.file_id] = false
}

function retryImage(att: MessageAttachment): void {
  // A failed load may be an expired ticket: fetch a fresh one before retrying.
  void refreshDownloadTicket()
  imgFailed[att.file_id] = false
  imgLoaded[att.file_id] = false
  retrySeq[att.file_id] = (retrySeq[att.file_id] ?? 0) + 1
}

function failVideo(att: MessageAttachment): void {
  videoFailed[att.file_id] = true
}
</script>

<template>
  <div v-if="attachments.length" class="flex flex-wrap gap-2 pt-1 max-w-full min-w-0">
    <template v-for="att in attachments" :key="att.file_id">
      <div v-if="att.kind === 'image'" class="relative group max-w-full">
        <button
          type="button"
          :aria-label="$t('chat.0191', { 0: att.filename })"
          class="rounded-xl overflow-hidden outline outline-1 -outline-offset-1 outline-black/[0.08] pressable hover:opacity-95 bg-[#F4F4F5] block max-w-full max-sm:min-h-10"
          @click="imgFailed[att.file_id] ? retryImage(att) : emit('previewImage', mediaSrc(att))"
        >
          <span v-if="imgFailed[att.file_id]" class="flex h-28 w-[148px] max-w-full flex-col items-center justify-center gap-1.5 text-[11px] text-[#8A8A93]">
            <ImageOff class="w-5 h-5" />
            <span>{{ $t('agents.0526') }}</span>
            <span class="inline-flex items-center gap-1 font-medium text-[#18181B]"><RotateCcw class="w-3 h-3" />{{ $t('chat.0190') }}</span>
          </span>
          <img
            v-else
            :src="imgSrc(att)"
            :alt="att.filename"
            loading="lazy"
            decoding="async"
            class="block max-w-full"
            :class="[singleImage ? 'w-full sm:max-w-[360px] max-h-[50vh] sm:max-h-[380px] object-contain' : 'w-[148px] h-[148px] sm:w-[172px] sm:h-[172px] object-cover', imgLoaded[att.file_id] ? '' : 'min-h-[160px] animate-pulse bg-[#ECECEF]']"
            @load="imgLoaded[att.file_id] = true"
            @error="failImage(att)"
          />
        </button>
        <a
          :href="mediaSrc(att)"
          :download="att.filename"
          target="_blank"
          @mouseenter="ensureDownloadTicket" @focus="ensureDownloadTicket" @pointerdown="ensureDownloadTicket"
          rel="noopener"
          :title="$t('common.3074')"
          class="absolute top-2 right-2 w-10 h-10 lg:w-7 lg:h-7 rounded-lg bg-black/55 text-white flex items-center justify-center opacity-100 lg:opacity-0 lg:group-hover:opacity-100 transition-opacity pressable"
          @click.stop
        >
          <Download class="w-3.5 h-3.5" />
        </a>
      </div>

      <div v-else-if="att.kind === 'video'" class="rounded-xl border border-[#EAEAEF] bg-[#0F1420] overflow-hidden max-w-full sm:max-w-[360px] w-full card-shadow">
        <video v-if="!videoFailed[att.file_id]" :src="imgSrc(att)" controls preload="metadata" playsinline class="w-full max-h-[260px] bg-black block" @error="failVideo(att)" />
        <div v-else class="min-h-[180px] flex flex-col items-center justify-center gap-1.5 text-[11px] text-[#A1A1AA] bg-black/40">
          <Film class="w-5 h-5" /><span>{{ $t('chat.0192') }}</span>
          <button type="button" class="inline-flex items-center gap-1 font-medium text-white pressable" @click="retryImage(att)"><RotateCcw class="w-3 h-3" />{{ $t('chat.0010') }}</button>
        </div>
        <div class="px-2.5 py-1.5 bg-[#F7F7F8] text-[#111113] flex items-center justify-between gap-2 text-[11px]">
          <span class="inline-flex items-center gap-1 min-w-0 truncate">
            <Film class="w-3.5 h-3.5 text-[#52525B] shrink-0" />
            <span class="truncate">{{ att.filename }}</span>
            <span v-if="att.size" class="text-[#8A8A93] shrink-0 tabular-nums">{{ formatSize(att.size) }}</span>
          </span>
          <span class="flex items-center gap-2 shrink-0">
            <button type="button" class="pressable text-[#18181B] hover:underline inline-flex items-center gap-0.5 font-medium max-sm:min-h-10" @click="openVideo(att)">
              <Maximize2 class="w-3 h-3" />{{ $t('chat.0193') }}</button>
            <a :href="mediaSrc(att)" :download="att.filename" target="_blank" rel="noopener" class="pressable text-[#18181B] hover:underline inline-flex items-center gap-0.5 font-medium max-sm:min-h-10" @mouseenter="ensureDownloadTicket" @focus="ensureDownloadTicket" @pointerdown="ensureDownloadTicket">
              <Download class="w-3 h-3" />{{ $t('agents.0369') }}</a>
          </span>
        </div>
      </div>

      <div v-else-if="att.kind === 'audio'" class="rounded-xl border border-[#EAEAEF] bg-[#F7F7F8] text-[#111113] p-2.5 max-w-full sm:max-w-[300px] w-full space-y-1.5 card-shadow">
        <div class="flex items-center justify-between gap-2 text-[11px]">
          <span class="inline-flex items-center gap-1 min-w-0 truncate font-medium">
            <Music class="w-3.5 h-3.5 text-[#52525B] shrink-0" />
            <span class="truncate">{{ att.filename }}</span>
          </span>
          <a :href="mediaSrc(att)" :download="att.filename" target="_blank" rel="noopener" class="pressable text-[#18181B] hover:underline shrink-0 max-sm:min-h-10 max-sm:inline-flex max-sm:items-center" @mouseenter="ensureDownloadTicket" @focus="ensureDownloadTicket" @pointerdown="ensureDownloadTicket">{{ $t('agents.0369') }}</a>
        </div>
        <audio :src="mediaSrc(att)" controls preload="metadata" class="w-full h-8" />
      </div>

      <div
        v-else
        class="flex items-center gap-2.5 px-3 py-2 rounded-xl bg-[#F7F7F8] border border-[#EAEAEF] text-xs text-[#111113] hover:border-[#C9C9D1] hover:bg-[#F4F4F5] transition-colors w-full max-w-full sm:max-w-[300px] min-w-0 overflow-hidden"
      >
        <a
          :href="mediaSrc(att)"
          target="_blank"
          rel="noopener"
          :title="$t('common.3151')"
          class="flex items-center gap-2.5 min-w-0 flex-1 max-sm:min-h-10"
        >
          <span
            class="px-1.5 py-1 rounded-md font-mono text-[10px] font-semibold shrink-0"
            :class="extLabel(att.filename) === 'PDF' ? 'bg-[#FEECEB] text-[#DC2626]' : 'bg-[#ECECEF] text-[#52525B]'"
          >{{ extLabel(att.filename) }}</span>
          <span class="min-w-0 flex-1">
            <span class="block truncate font-medium text-[#111113]">{{ att.filename }}</span>
            <span class="flex items-center gap-1.5 text-[10px] text-[#8A8A93]">
              <span v-if="att.size" class="tabular-nums">{{ formatSize(att.size) }}</span>
              <span v-if="att.source === 'vm_direct'" class="text-[#52525B]">{{ $t('chat.0194') }}</span>
              <span v-else-if="extLabel(att.filename) === 'PDF'" class="text-[#52525B]">{{ $t('chat.0195') }}</span>
            </span>
          </span>
        </a>
        <a
          :href="mediaSrc(att)"
          :download="att.filename"
          target="_blank"
          @mouseenter="ensureDownloadTicket" @focus="ensureDownloadTicket" @pointerdown="ensureDownloadTicket"
          rel="noopener"
          :title="$t('common.3229')"
          class="w-10 h-10 lg:w-7 lg:h-7 rounded-lg hover:bg-white text-[#52525B] flex items-center justify-center shrink-0 pressable"
          @click.stop
        >
          <Download class="w-3.5 h-3.5" />
        </a>
      </div>
    </template>
  </div>
</template>
