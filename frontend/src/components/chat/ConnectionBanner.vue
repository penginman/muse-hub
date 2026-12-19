<script setup lang="ts">
import { computed } from 'vue'
import type { WsConnectionState } from '@/stores/ws'

const props = defineProps<{
  state: WsConnectionState
  /** Delayed disconnect notice from the ws store (avoids banner flash). */
  reconnecting: boolean
  /** Offline-outbox entries for this channel waiting to send. */
  pendingCount?: number
}>()

const emit = defineEmits<{ (e: 'reconnect'): void }>()

const visible = computed(
  () => props.state === 'offline' || props.state === 'resyncing' || props.reconnecting
    || (props.pendingCount ?? 0) > 0,
)
const labelKey = computed(() => {
  if (props.state === 'offline') return 'chat.0260'
  if (props.state === 'resyncing') return 'chat.0261'
  return 'chat.0257'
})
const showReconnectButton = computed(() => props.state !== 'resyncing')
</script>

<template>
  <div
    v-if="visible"
    class="flex items-center justify-center gap-2 border-b border-[#FDE68A] bg-[#FEF3C7] px-3 py-1 text-[11px] text-[#92400E]"
    role="status"
  >
    {{ $t(labelKey) }}
    <span v-if="(pendingCount ?? 0) > 0">{{ $t('chat.0262', { 0: pendingCount ?? 0 }) }}</span>
    <button
      v-if="showReconnectButton"
      type="button"
      class="font-semibold underline underline-offset-2"
      @click="emit('reconnect')"
    >
      {{ $t('chat.0258') }}
    </button>
  </div>
</template>
