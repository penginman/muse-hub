<script setup lang="ts">
import { Paperclip, RotateCcw, X } from 'lucide-vue-next'
import { withDownloadTicket } from '@/api/downloadTicket'
import type { MessageAttachment } from '@/types/muse'

const props = defineProps<{
  attachments: MessageAttachment[]
  uploading: boolean
  progress?: number
  failedIndexes?: number[]
}>()
const emit = defineEmits<{
  (e: 'remove', index: number): void
  (e: 'retry', index: number): void
}>()

function mediaSrc(att: MessageAttachment): string {
  return withDownloadTicket(att.url)
}

function isFailed(index: number): boolean {
  return (props.failedIndexes ?? []).includes(index)
}

/** Truncate from the middle and keep the extension so long filenames stay readable at 320px. */
function displayName(name: string): string {
  if (name.length <= 18) return name
  const dot = name.lastIndexOf('.')
  const ext = dot > 0 ? name.slice(dot) : ''
  const base = dot > 0 ? name.slice(0, dot) : name
  const keep = Math.max(8, 16 - ext.length)
  return `${base.slice(0, keep)}…${ext}`
}
</script>

<template>
  <div v-if="attachments.length || uploading" class="flex items-center gap-2 overflow-x-auto whitespace-nowrap feishu-scroll px-3 pt-2">
    <div
      v-for="(att, idx) in attachments"
      :key="att.file_id"
      class="flex shrink-0 items-center gap-1.5 rounded-lg border px-2 py-1 text-xs"
      :class="isFailed(idx) ? 'border-[#FECACA] bg-[#FEF2F2]' : 'border-[#EAEAEF] bg-[#F7F7F8]'"
    >
      <img v-if="att.kind === 'image'" :src="mediaSrc(att)" alt="" class="h-8 w-8 rounded object-cover" />
      <Paperclip v-else class="h-3.5 w-3.5 shrink-0 text-[#52525B]" />
      <span class="max-w-[132px] truncate text-[#111113]" :title="att.filename">{{ displayName(att.filename) }}</span>
      <span v-if="isFailed(idx)" class="shrink-0 text-[11px] font-medium text-[#DC2626]">{{ $t('chat.0157') }}</span>
      <button
        v-if="isFailed(idx)"
        type="button"
        :aria-label="$t('chat.0158', { 0: att.filename })"
        class="inline-flex min-h-10 min-w-10 shrink-0 items-center justify-center gap-0.5 text-[11px] text-[#18181B] hover:underline lg:min-h-7 lg:min-w-7"
        @click.stop="emit('retry', idx)"
      >
        <RotateCcw class="h-3 w-3" />{{ $t('agents.0163') }}</button>
      <button
        type="button"
        :aria-label="$t('chat.0159', { 0: att.filename })"
        class="grid h-10 w-10 shrink-0 place-items-center text-[#52525B] hover:text-[#DC2626] lg:h-7 lg:w-7"
        @click.stop="emit('remove', idx)"
       :title="$t('chat.0159', { 0: att.filename })">
        <X class="h-4 w-4" />
      </button>
    </div>
    <span v-if="uploading" class="inline-flex shrink-0 items-center gap-1.5 text-xs text-[#52525B]">
      <span class="inline-block h-1.5 w-16 overflow-hidden rounded-full bg-[#EAEAEF]">
        <span class="block h-full rounded-full bg-[#18181B] transition-[width]" :style="{ width: `${Math.min(100, Math.max(0, progress ?? 35))}%` }" />
      </span>
      <span class="tabular-nums">{{ progress !== undefined ? $t('chat.0160', { 0: progress }) : $t('chat.0161') }}</span>
    </span>
  </div>
</template>
