<script setup lang="ts">
import { computed, ref } from 'vue'
import { ExternalLink, KeyRound, Pencil, RotateCw, X } from 'lucide-vue-next'
import { useOverlayLayer } from '@/components/layout/overlayLayer'
import { agentStatusMeta } from '@/utils/chatComposer'
import type { AgentOut } from '@/types/muse'

const props = defineProps<{ open: boolean; agents: AgentOut[] }>()
const emit = defineEmits<{
  (e: 'close'): void
  (e: 'cloudLogin', agent: AgentOut): void
  (e: 'editAgent', agent: AgentOut): void
}>()

const dialogRoot = ref<HTMLElement | null>(null)
const accounts = computed(() => props.agents.filter((agent) => agent.transport === 'muse_direct'))

useOverlayLayer({
  isOpen: () => props.open,
  root: () => dialogRoot.value,
  dismiss: () => emit('close'),
})
</script>

<template>
  <div v-if="open" class="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4 backdrop-blur-sm animate-fade" @click.self="emit('close')">
    <section ref="dialogRoot" data-testid="muse-account-center" role="dialog" aria-modal="true" :aria-label="$t('agents.0203')" class="flex max-h-[82vh] w-full max-w-2xl flex-col overflow-hidden rounded-2xl border border-[#EAEAEF] bg-white shadow-2xl animate-popover dark:border-[#2A2A31] dark:bg-[#17181C]">
      <header class="flex items-start justify-between gap-3 border-b border-[#F1F1F3] px-5 py-4 dark:border-[#2A2A31]">
        <div>
          <h2 class="flex items-center gap-2 text-sm font-semibold text-[#111113] dark:text-[#E5E6EB]"><KeyRound :size="16" class="text-[#2563EB] dark:text-[#60A5FA]" />{{ $t('agents.0203') }}</h2>
          <p class="mt-1 text-[11px] text-[#8A8A93]">{{ $t('agents.0123') }}</p>
        </div>
        <button type="button" aria-label="Close" class="grid h-8 w-8 shrink-0 place-items-center rounded-lg text-[#8A8A93] hover:bg-[#F4F4F5] hover:text-[#111113] dark:hover:bg-[#24262E]" @click="emit('close')"><X :size="16" /></button>
      </header>

      <div class="feishu-scroll min-h-0 flex-1 overflow-y-auto px-5 py-4">
        <p v-if="accounts.length === 0" class="py-10 text-center text-xs text-[#8A8A93]">{{ $t('agents.0197') }}</p>
        <div v-else class="space-y-2">
          <p class="text-[11px] font-medium text-[#8A8A93]">{{ $t('agents.0186') }} · {{ accounts.length }}</p>
          <article v-for="agent in accounts" :key="agent.id" data-testid="muse-account-row" class="rounded-xl border border-[#EAEAEF] bg-[#F7F7F8] px-4 py-3 dark:border-[#2A2A31] dark:bg-[#1E1F24]">
            <div class="flex flex-wrap items-center justify-between gap-2">
              <div class="min-w-0">
                <p class="truncate text-[13px] font-semibold text-[#111113] dark:text-[#E5E6EB]">{{ agent.display_name }}</p>
                <p class="mt-0.5 flex flex-wrap items-center gap-x-2 text-[11px] text-[#8A8A93]">
                  <span>@{{ agent.handle }}</span>
                  <span class="inline-flex items-center gap-1"><i class="h-1.5 w-1.5 rounded-full" :class="agentStatusMeta(agent.status).dotClass" />{{ agentStatusMeta(agent.status).label }}</span>
                  <span v-if="!agent.has_muse_cookie" class="text-[#DC2626] dark:text-[#F87171]">{{ $t('agents.0132') }}</span>
                </p>
              </div>
              <div class="flex shrink-0 items-center gap-1.5">
                <a data-testid="muse-login-email-link" href="https://accountscenter.meta.com/" target="_blank" rel="noopener noreferrer" class="inline-flex h-8 items-center gap-1 rounded-lg border border-[#E4E4E8] bg-white px-2.5 text-[11px] text-[#52525B] hover:bg-[#F4F4F5] dark:border-[#2A2A31] dark:bg-[#17181C] dark:text-[#A9AEB8]"><ExternalLink :size="12" />{{ $t('agents.0929') }}</a>
                <button type="button" class="inline-flex h-8 items-center gap-1 rounded-lg border border-[#E4E4E8] bg-white px-2.5 text-[11px] text-[#52525B] hover:bg-[#F4F4F5] dark:border-[#2A2A31] dark:bg-[#17181C] dark:text-[#A9AEB8]" @click="emit('editAgent', agent)"><Pencil :size="12" />{{ $t('vm.0066') }}</button>
                <button type="button" class="inline-flex h-8 items-center gap-1 rounded-lg bg-[#18181B] px-2.5 text-[11px] font-medium text-white hover:bg-[#27272A]" @click="emit('cloudLogin', agent)"><RotateCw :size="12" />{{ $t('agents.0447') }}</button>
              </div>
            </div>
          </article>
        </div>
      </div>
    </section>
  </div>
</template>
