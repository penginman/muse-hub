<script setup lang="ts">
import { computed } from 'vue'
import { AlertTriangle, ChevronRight } from 'lucide-vue-next'
import { t as i18nText } from '@/i18n'
import { useLiveRuns } from '@/composables/useLiveRuns'
import type { AgentOut, MessageOut } from '@/types/muse'

const props = defineProps<{ channelId: number | null; members: AgentOut[]; messages?: MessageOut[] }>()
const emit = defineEmits<{ (e: 'openActivity'): void }>()

const { rows } = useLiveRuns({
  channelId: () => props.channelId,
  members: () => props.members,
  messages: () => props.messages ?? [],
})

const anyStalled = computed(() => rows.value.some((row) => row.stalled))
const label = computed(() => {
  const names = [...new Map(rows.value.map((row) => [row.agentId, row.displayName])).values()]
  if (!names.length) return ''
  if (names.length > 1) return i18nText('layout.0105', { 0: names.slice(0, 2).join('、'), 1: names.length })
  const row = rows.value[0]
  if (row.stalled) return i18nText('layout.0108', { 0: names[0] })
  if (row.status === 'waiting_approval') return i18nText('layout.0103', { 0: names[0] })
  if (row.status === 'queued') return i18nText('layout.0104', { 0: names[0] })
  return i18nText('layout.0102', { 0: names[0] })
})
</script>

<template>
  <div v-if="rows.length" class="shrink-0 px-3 sm:px-6 pt-2 bg-white">
    <button
      type="button"
      class="mx-auto flex h-9 w-full max-w-[780px] items-center gap-2 rounded-full border px-3 text-left text-xs pressable"
      :class="anyStalled
        ? 'border-[#F5D6A8] bg-[#FFFBF4] text-[#AD4E00] dark:border-[#B45309]/40 dark:bg-[#B45309]/15 dark:text-[#FBBF24]'
        : 'border-[#ECECF1] bg-[#FAFAFB] text-[#52525B] hover:bg-[#F4F4F5]'"
      :aria-label="$t('layout.0106')"
      @click="emit('openActivity')"
    >
      <AlertTriangle v-if="anyStalled" class="h-3.5 w-3.5 shrink-0" />
      <span v-else class="relative flex h-4 w-4 shrink-0 items-center justify-center">
        <span class="absolute h-3.5 w-3.5 rounded-full bg-[#E4E4E8]" />
        <span class="h-1.5 w-1.5 animate-pulse rounded-full bg-[#18181B]" />
      </span>
      <span class="min-w-0 flex-1 truncate">{{ label }}</span>
      <ChevronRight class="h-3.5 w-3.5 shrink-0 text-[#A1A1AA]" />
    </button>
  </div>
</template>
