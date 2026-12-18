<script setup lang="ts">
import { computed, ref } from 'vue'
import { Image as ImageIcon, ImageOff, FileText, Download, LocateFixed, RefreshCw } from 'lucide-vue-next'
import { getStoredToken } from '@/api/client'
import { formatChatTime, formatDateDivider } from '@/utils/chatTime'
import SkeletonList from '@/components/shared/SkeletonList.vue'
import type { MessageAttachment, MessageOut } from '@/types/muse'

interface GalleryItem {
  att: MessageAttachment
  msgId: number
  sender: string
  createdAt: string
}

const props = defineProps<{ messages: MessageOut[]; loading?: boolean }>()

const emit = defineEmits<{
  (e: 'previewImage', url: string): void
  (e: 'jumpMessage', msgId: number): void
}>()

const filter = ref<'all' | 'image' | 'media' | 'file'>('all')
const failedKeys = ref<string[]>([])

const items = computed<GalleryItem[]>(() => {
  const out: GalleryItem[] = []
  for (let i = props.messages.length - 1; i >= 0; i -= 1) {
    const m = props.messages[i]
    for (const att of m.meta?.attachments || []) {
      if (filter.value === 'image' && att.kind !== 'image') continue
      if (filter.value === 'media' && att.kind !== 'video' && att.kind !== 'audio') continue
      if (filter.value === 'file' && att.kind !== 'file') continue
      out.push({ att, msgId: m.id, sender: m.sender_name, createdAt: m.created_at })
    }
  }
  return out
})

const imageCount = computed(() =>
  props.messages.reduce((sum, m) => sum + (m.meta?.attachments || []).filter((a) => a.kind === 'image').length, 0),
)
const mediaCount = computed(() =>
  props.messages.reduce((sum, m) => sum + (m.meta?.attachments || []).filter((a) => a.kind === 'video' || a.kind === 'audio').length, 0),
)
const fileCount = computed(() =>
  props.messages.reduce((sum, m) => sum + (m.meta?.attachments || []).filter((a) => a.kind === 'file').length, 0),
)
const totalCount = computed(() => imageCount.value + mediaCount.value + fileCount.value)

function chipClass(active: boolean): string {
  return active
    ? 'bg-[#18181B] border-[#18181B] text-white font-medium'
    : 'border-[#EAEAEF] text-[#52525B] hover:bg-[#F4F4F5]'
}

function mediaSrc(att: MessageAttachment): string {
  const token = getStoredToken()
  if (!token) return att.url
  if (!att.url.startsWith('/api/media/') && !att.url.startsWith('/api/agents/')) return att.url
  return `${att.url}${att.url.includes('?') ? '&' : '?'}token=${encodeURIComponent(token)}`
}

function formatSize(bytes?: number): string {
  if (!bytes) return ''
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
}

function markFailed(key: string) {
  if (!failedKeys.value.includes(key)) failedKeys.value = [...failedKeys.value, key]
}

function retryImage(key: string) {
  failedKeys.value = failedKeys.value.filter((k) => k !== key)
}
</script>

<template>
  <div class="flex-1 overflow-y-auto feishu-scroll p-3 space-y-3 text-xs">
    <SkeletonList v-if="loading" :rows="5" />
    <template v-else>
    <div class="flex items-center gap-1.5 flex-wrap">
      <button
        type="button"
        :aria-pressed="filter === 'all'"
        class="min-h-10 sm:min-h-8 px-2.5 py-1 rounded-full border transition"
        :class="chipClass(filter === 'all')"
        @click="filter = 'all'"
      >{{ $t('chat.0001') }}{{ totalCount }})
      </button>
      <button
        type="button"
        :aria-pressed="filter === 'image'"
        class="min-h-10 sm:min-h-8 px-2.5 py-1 rounded-full border transition inline-flex items-center gap-1"
        :class="chipClass(filter === 'image')"
        @click="filter = 'image'"
      >
        <ImageIcon class="w-3 h-3" />{{ $t('chat.0002') }}{{ imageCount }})
      </button>
      <button
        v-if="mediaCount > 0"
        type="button"
        :aria-pressed="filter === 'media'"
        class="min-h-10 sm:min-h-8 px-2.5 py-1 rounded-full border transition inline-flex items-center gap-1"
        :class="chipClass(filter === 'media')"
        @click="filter = 'media'"
      >{{ $t('chat.0003') }}{{ mediaCount }})
      </button>
      <button
        type="button"
        :aria-pressed="filter === 'file'"
        class="min-h-10 sm:min-h-8 px-2.5 py-1 rounded-full border transition inline-flex items-center gap-1"
        :class="chipClass(filter === 'file')"
        @click="filter = 'file'"
      >
        <FileText class="w-3 h-3" />{{ $t('chat.0004') }}{{ fileCount }})
      </button>
    </div>

    <div v-if="items.length === 0" class="py-10 text-center text-[#8A8A93] space-y-1">
      <p>{{ totalCount === 0 ? $t('chat.0005') : $t('chat.0006') }}</p>
      <p class="text-[11px]">{{ totalCount === 0 ? $t('chat.0007') : $t('chat.0008') }}</p>
      <button v-if="totalCount > 0" type="button" class="min-h-10 px-3 rounded-full border border-[#EAEAEF] text-[#111113] hover:bg-[#F4F4F5]" @click="filter = 'all'">{{ $t('chat.0009') }}</button>
    </div>

    <div class="grid grid-cols-1 gap-2.5">
      <div
        v-for="(it, idx) in items"
        :key="`${it.msgId}-${it.att.file_id}-${idx}`"
        class="rounded-xl border border-[#EAEAEF] bg-white overflow-hidden hover:border-[#18181B]/30 transition"
      >
        <img
          v-if="it.att.kind === 'image' && !failedKeys.includes(it.att.file_id)"
          :src="mediaSrc(it.att)"
          :alt="it.att.filename"
          loading="lazy"
          decoding="async"
          class="block w-full max-h-40 object-cover bg-white cursor-zoom-in border-b border-[#EAEAEF]"
          @click="emit('previewImage', mediaSrc(it.att))"
          @error="markFailed(it.att.file_id)"
        />
        <div v-else-if="it.att.kind === 'image'" class="flex flex-col items-center justify-center gap-1.5 h-32 bg-[#FAFAFB] text-[#8A8A93] border-b border-[#EAEAEF]">
          <ImageOff class="w-5 h-5" />
          <span>{{ $t('agents.0526') }}</span>
          <button type="button" class="min-h-10 sm:min-h-8 px-2 rounded-full border border-[#EAEAEF] text-[#111113] hover:bg-[#F4F4F5] inline-flex items-center gap-1" @click="retryImage(it.att.file_id)">
            <RefreshCw class="w-3 h-3" />{{ $t('chat.0010') }}</button>
        </div>
        <video
          v-else-if="it.att.kind === 'video'"
          :src="mediaSrc(it.att)"
          controls
          preload="metadata"
          playsinline
          class="w-full max-h-40 bg-black border-b border-[#EAEAEF] block"
        />
        <audio
          v-else-if="it.att.kind === 'audio'"
          :src="mediaSrc(it.att)"
          controls
          preload="metadata"
          class="w-full px-2 pt-2 min-h-10"
        />
        <div class="p-2.5 space-y-1">
          <div class="flex items-center justify-between gap-2">
            <span class="font-medium text-[#111113] truncate" :title="it.att.filename">{{ it.att.filename }}</span>
            <span v-if="it.att.size" class="text-[10px] text-[#8A8A93] shrink-0">{{ formatSize(it.att.size) }}</span>
          </div>
          <div class="flex items-center justify-between text-[11px] text-[#8A8A93]">
            <span class="truncate">{{ it.sender }} · {{ formatDateDivider(it.createdAt) }} {{ formatChatTime(it.createdAt) }}</span>
            <div class="flex items-center gap-0.5 shrink-0">
              <button type="button" :title="$t('common.0851')" :aria-label="$t('common.0851')" class="w-10 h-10 sm:w-7 sm:h-7 flex items-center justify-center rounded-lg hover:bg-[#F4F4F5] hover:text-[#111113] text-[#52525B]" @click="emit('jumpMessage', it.msgId)">
                <LocateFixed class="w-3.5 h-3.5" />
              </button>
              <a :href="mediaSrc(it.att)" :download="it.att.filename" target="_blank" rel="noopener" :title="$t('common.0889')" :aria-label="$t('common.0889')" class="w-10 h-10 sm:w-7 sm:h-7 flex items-center justify-center rounded-lg hover:bg-[#F4F4F5] hover:text-[#111113] text-[#52525B]">
                <Download class="w-3.5 h-3.5" />
              </a>
            </div>
          </div>
        </div>
      </div>
    </div>
    </template>
  </div>
</template>
