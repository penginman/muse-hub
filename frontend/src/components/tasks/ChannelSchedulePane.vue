<script setup lang="ts">
import ScheduledJobsSection from './ScheduledJobsSection.vue'
import type { AgentOut, ChannelOut } from '@/types/muse'

defineProps<{
  channelId: number | null
  agents: AgentOut[]
  channels: ChannelOut[]
}>()

const emit = defineEmits<{
  (e: 'toast', payload: { text: string; tone: 'info' | 'success' | 'error' }): void
  (e: 'countChange', count: number): void
}>()
</script>

<template>
  <div class="flex-1 overflow-y-auto feishu-scroll p-3 space-y-3 text-xs">
    <ScheduledJobsSection :channel-id="channelId" :agents="agents" :channels="channels" @toast="emit('toast', $event)" @count-change="emit('countChange', $event)" />
  </div>
</template>
