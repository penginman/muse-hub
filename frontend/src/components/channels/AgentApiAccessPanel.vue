<script setup lang="ts">
import { onMounted, ref, watch } from 'vue'
import { KeyRound, RefreshCw, Ban } from 'lucide-vue-next'
import { agentApiAccessApi, type AgentApiAccess, type AgentApiPermission } from '@/api/agentApiAccess'
import { formatChatTime } from '@/utils/chatTime'
import { t as i18nText } from '@/i18n'

const props = defineProps<{ agentId: number; agentName?: string; agentHandle?: string; embedded?: boolean }>()
const emit = defineEmits<{
  (e: 'toast', payload: { text: string; tone: 'info' | 'success' | 'error' }): void
}>()

const access = ref<AgentApiAccess | null>(null)
const loadFailed = ref(false)
const busyKey = ref<string | null>(null)
const confirming = ref<'revoke' | 'rotate' | null>(null)
let loadSeq = 0

async function load(): Promise<void> {
  const seq = ++loadSeq
  loadFailed.value = false
  try {
    const result = await agentApiAccessApi.get(props.agentId)
    if (seq === loadSeq) access.value = result
  } catch {
    if (seq === loadSeq) loadFailed.value = true
  }
}

async function togglePermission(permission: AgentApiPermission): Promise<void> {
  if (busyKey.value) return
  busyKey.value = permission.key
  const next = !permission.enabled
  permission.enabled = next
  try {
    const result = await agentApiAccessApi.setPermission(props.agentId, permission.key, next)
    if (result.permissions.length) access.value = result
  } catch (error) {
    permission.enabled = !next
    emit('toast', { text: error instanceof Error ? error.message : i18nText('layout.0131'), tone: 'error' })
  } finally {
    busyKey.value = null
  }
}

async function runAction(action: 'revoke' | 'rotate'): Promise<void> {
  if (busyKey.value) return
  // Revoke/rotate break the current token: require a second confirming click.
  if (confirming.value !== action) {
    confirming.value = action
    return
  }
  confirming.value = null
  busyKey.value = action
  try {
    access.value = await agentApiAccessApi[action](props.agentId)
    emit('toast', {
      text: i18nText(action === 'revoke' ? 'layout.0129' : 'layout.0130'),
      tone: 'success',
    })
  } catch (error) {
    emit('toast', { text: error instanceof Error ? error.message : i18nText('layout.0131'), tone: 'error' })
  } finally {
    busyKey.value = null
  }
}

watch(() => props.agentId, () => { access.value = null; void load() })
onMounted(load)
</script>

<template>
  <div :class="embedded ? 'bg-white p-4' : 'rounded-xl border border-[#E8E8EC] bg-white p-3'" data-testid="agent-api-access-panel">
    <div class="flex items-center gap-1.5">
      <KeyRound class="h-3.5 w-3.5 shrink-0 text-[#8A8A93]" />
      <span class="min-w-0 flex-1 truncate text-[12px] font-semibold text-[#111113]">
        {{ agentName || $t('layout.0123') }}
        <span v-if="agentHandle" class="font-normal text-[#8A8A93]">@{{ agentHandle }}</span>
      </span>
      <span
        v-if="access && !access.exists"
        data-testid="api-access-not-created"
        class="rounded-full bg-[#FEF3C7] px-1.5 py-0.5 text-[10px] font-medium text-[#92400E] dark:bg-[#92400E]/25 dark:text-[#FCD34D]"
      >{{ $t('layout.0145') }}</span>
      <span
        v-if="access?.revoked"
        class="rounded-full bg-[#FEF2F2] px-1.5 py-0.5 text-[10px] font-medium text-[#DC2626] dark:bg-[#DC2626]/15"
      >{{ $t('layout.0128') }}</span>
    </div>

    <div v-if="loadFailed" class="py-3 text-center text-[11.5px] text-[#8A8A93]">
      {{ $t('layout.0132') }}
      <button type="button" class="ml-1 font-medium text-[#52525B] underline pressable" @click="load">
        {{ $t('layout.0133') }}
      </button>
    </div>
    <div v-else-if="!access" class="py-3 text-center text-[11.5px] text-[#8A8A93]">{{ $t('layout.0134') }}</div>
    <template v-else>
      <div class="mt-2 space-y-1 text-[11px] text-[#8A8A93]">
        <div class="flex items-center justify-between gap-2">
          <span>{{ $t('layout.0124') }}</span>
          <span class="truncate font-mono text-[#52525B]" data-testid="token-hash-masked">
            {{ access.tokenHashMasked || '—' }}
          </span>
        </div>
        <div class="flex items-center justify-between gap-2">
          <span>{{ $t('layout.0125') }}</span>
          <span class="text-[#52525B]">
            {{ access.lastUsedAt ? formatChatTime(access.lastUsedAt) : $t('layout.0126') }}
          </span>
        </div>
      </div>

      <div class="mt-2.5 border-t border-[#ECECEF] pt-2">
        <div class="mb-1 text-[11px] font-medium text-[#52525B]">{{ $t('layout.0127') }}</div>
        <div v-if="access.permissions.length === 0" class="py-1 text-[11.5px] text-[#8A8A93]">—</div>
        <label
          v-for="permission in access.permissions"
          :key="permission.key"
          class="flex cursor-pointer items-center justify-between gap-2 py-1.5"
        >
          <span class="min-w-0">
            <span class="block truncate text-[12px] text-[#111113]">{{ permission.label }}</span>
            <span class="block truncate font-mono text-[10px] text-[#8A8A93]">{{ permission.key }}</span>
          </span>
          <button
            type="button"
            role="switch"
            :aria-checked="permission.enabled"
            :aria-label="permission.label"
            :data-testid="`permission-${permission.key}`"
            :disabled="busyKey !== null || access.revoked || !access.exists"
            class="relative h-5 w-9 shrink-0 rounded-full transition-colors pressable disabled:opacity-50"
            :class="permission.enabled ? 'bg-[#18181B] dark:bg-[#E4E4E7]' : 'bg-[#E4E4E8] dark:bg-white/15'"
            @click="togglePermission(permission)"
          >
            <span
              class="absolute top-0.5 h-4 w-4 rounded-full bg-white shadow transition-all dark:bg-[#18181B]"
              :class="permission.enabled ? 'left-[18px]' : 'left-0.5'"
            />
          </button>
        </label>
      </div>

      <div class="mt-2.5 flex gap-2 border-t border-[#ECECEF] pt-2.5">
        <button
          type="button"
          data-testid="api-access-rotate"
          :disabled="busyKey !== null"
          class="inline-flex h-8 flex-1 items-center justify-center gap-1 rounded-xl border border-[#E4E4E8] bg-white px-2 text-[11.5px] font-medium text-[#52525B] pressable disabled:opacity-50 dark:hover:bg-white/10"
          @click="runAction('rotate')"
        >
          <RefreshCw class="h-3.5 w-3.5" />{{ confirming === 'rotate' ? $t('layout.0137') : (access.exists ? $t('layout.0135') : $t('layout.0146')) }}
        </button>
        <button
          type="button"
          data-testid="api-access-revoke"
          :disabled="busyKey !== null || access.revoked || !access.exists"
          class="inline-flex h-8 flex-1 items-center justify-center gap-1 rounded-xl border border-[#FECACA] bg-white px-2 text-[11.5px] font-medium text-[#DC2626] pressable disabled:opacity-50 dark:border-[#DC2626]/40 dark:hover:bg-[#DC2626]/10"
          @click="runAction('revoke')"
        >
          <Ban class="h-3.5 w-3.5" />{{ confirming === 'revoke' ? $t('layout.0138') : $t('layout.0136') }}
        </button>
        <button
          v-if="confirming"
          type="button"
          data-testid="api-access-cancel"
          class="inline-flex h-8 items-center justify-center rounded-xl px-2 text-[11.5px] font-medium text-[#8A8A93] pressable"
          @click="confirming = null"
        >{{ $t('layout.0139') }}</button>
      </div>
    </template>
  </div>
</template>
