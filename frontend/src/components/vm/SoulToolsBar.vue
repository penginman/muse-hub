<script setup lang="ts">import { t as i18nText } from '@/i18n'

import { computed, ref, watch } from 'vue'
import {
  AlertTriangle, Brain, CheckCircle2, Eye, GitCompare, Loader2, Pencil, RefreshCw, Wrench,
} from 'lucide-vue-next'
import { fleetMemoryApi } from '@/api/fleetMemory'
import { workspaceApi } from '@/api/workspace'
import { buildLineDiff, renderMarkdownLite, workspaceExtApi } from '@/api/workspaceExt'
import type { AgentOut } from '@/types/muse'

const props = withDefaults(defineProps<{ agent: AgentOut | null; draft?: string; original?: string; file?: string; originalReady?: boolean }>(), {
  draft: '',
  original: '',
  file: '',
  originalReady: false,
})
const emit = defineEmits<{ (e: 'toast', payload: { text: string; tone: 'info' | 'success' | 'error' }): void }>()

type ToolMode = 'edit' | 'preview' | 'diff'

// Phase 1 of the shared-workspace rollout hides the hubctl health/repair
// entry point; keep the implementation around for the phase-2 cleanup.
const SHOW_HUBCTL_BUTTON = false

const mode = ref<ToolMode>('edit')
const memoryBusy = ref<'' | 'consolidate' | 'reindex'>('')
const hubctlChecking = ref(false)
const hubctlReady = ref(false)
const hubctlError = ref(false)
const repairing = ref(false)
const baseline = ref('')
let hubSeq = 0
let baseSeq = 0

const draftText = computed(() => props.draft ?? '')
const previewHtml = computed(() => renderMarkdownLite(draftText.value))
const diffLines = computed(() => buildLineDiff(props.original || baseline.value, draftText.value))
const diffStats = computed(() => ({
  added: diffLines.value.filter((line) => line.type === 'add').length,
  removed: diffLines.value.filter((line) => line.type === 'del').length,
}))

const modeButtons: Array<{ key: ToolMode; label: string; icon: typeof Pencil }> = [
  { key: 'edit', label: i18nText("vm.0066"), icon: Pencil },
  { key: 'preview', label: i18nText("agents.0528"), icon: Eye },
  { key: 'diff', label: i18nText("vm.0067"), icon: GitCompare },
]

function failText(err: unknown, fallback: string): string {
  return err instanceof Error && err.message ? err.message : fallback
}

async function loadHubctl(): Promise<void> {
  const agentId = props.agent?.id
  const seq = ++hubSeq
  hubctlError.value = false
  hubctlReady.value = false
  if (!props.agent) return
  hubctlChecking.value = true
  try {
    const status = await workspaceExtApi.hubctlStatus(agentId as number)
    if (seq !== hubSeq || props.agent?.id !== agentId) return
    hubctlReady.value = status.installed && status.agents_md_has_hubctl
  } catch {
    if (seq !== hubSeq || props.agent?.id !== agentId) return
    hubctlError.value = true
  } finally {
    if (seq === hubSeq) hubctlChecking.value = false
  }
}

async function loadBaseline(): Promise<void> {
  const agentId = props.agent?.id
  const file = props.file
  const seq = ++baseSeq
  baseline.value = ''
  if (!agentId || !file || props.original || props.originalReady) return
  try {
    const payload = await workspaceApi.readFiles(agentId)
    if (seq !== baseSeq || props.agent?.id !== agentId || props.file !== file) return
    baseline.value = payload.files[file] ?? ''
  } catch {
    if (seq !== baseSeq) return
    baseline.value = ''
  }
}

async function repairHubctl(): Promise<void> {
  if (!props.agent || repairing.value) return
  repairing.value = true
  try {
    const result = await workspaceExtApi.repairHubctl(props.agent.id)
    hubctlReady.value = result.health.installed
    hubctlError.value = false
    emit('toast', {
      text: result.agents_md_updated ? i18nText("vm.0068") : i18nText("vm.0069"),
      tone: 'success',
    })
  } catch (err) {
    emit('toast', { text: failText(err, i18nText("vm.0070")), tone: 'error' })
  } finally {
    repairing.value = false
  }
}

async function runMemory(action: 'consolidate' | 'reindex'): Promise<void> {
  if (!props.agent || memoryBusy.value) return
  memoryBusy.value = action
  try {
    const result = action === 'consolidate'
      ? await fleetMemoryApi.consolidate(props.agent.id)
      : await fleetMemoryApi.reindex(props.agent.id)
    emit('toast', {
      text: action === 'consolidate' ? i18nText("vm.0071", { 0: result.handle }) : i18nText("vm.0072", { 0: result.handle }),
      tone: 'success',
    })
  } catch (err) {
    emit('toast', { text: failText(err, action === 'consolidate' ? i18nText("vm.0073") : i18nText("vm.0074")), tone: 'error' })
  } finally {
    memoryBusy.value = ''
  }
}

watch(() => props.agent?.id, () => { if (SHOW_HUBCTL_BUTTON) void loadHubctl() }, { immediate: true })
watch(() => [props.agent?.id, props.file], () => { void loadBaseline() }, { immediate: true })
</script>

<template>
  <div class="rounded-xl border border-[#EAEAEF] bg-white dark:border-white/10 dark:bg-[#111113]">
    <div class="flex flex-wrap items-center gap-2 px-2 py-1.5">
      <div class="flex items-center gap-0.5 rounded-lg bg-[#F4F4F5] p-0.5 dark:bg-white/5">
        <button
          v-for="item in modeButtons"
          :key="item.key"
          type="button"
          class="inline-flex items-center gap-1 rounded-md px-2 py-1 text-[11px] font-medium transition"
          :class="mode === item.key
            ? 'bg-white text-[#18181B] shadow-sm dark:bg-[#18181B]/20 dark:text-[#D4D4D8]'
            : 'text-[#52525B] hover:text-[#111113] dark:text-[#8A8A93] dark:hover:text-white'"
          @click="mode = item.key"
        >
          <component :is="item.icon" class="h-3.5 w-3.5" /> {{ item.label }}
        </button>
      </div>
      <span class="flex-1" />
      <button
        type="button"
        class="inline-flex items-center gap-1 rounded-lg border border-[#EAEAEF] px-2 py-1 text-[11px] text-[#111113] hover:border-[#18181B] hover:text-[#18181B] disabled:cursor-not-allowed disabled:opacity-50 dark:border-white/15 dark:text-[#E4E4E7] dark:hover:border-[#D4D4D8] dark:hover:text-[#D4D4D8]"
        :disabled="!agent || Boolean(memoryBusy)"
        @click="runMemory('consolidate')"
      >
        <Loader2 v-if="memoryBusy === 'consolidate'" class="h-3.5 w-3.5 animate-spin" />
        <Brain v-else class="h-3.5 w-3.5" />{{ $t('vm.0075') }}</button>
      <button
        type="button"
        class="inline-flex items-center gap-1 rounded-lg border border-[#EAEAEF] px-2 py-1 text-[11px] text-[#111113] hover:border-[#18181B] hover:text-[#18181B] disabled:cursor-not-allowed disabled:opacity-50 dark:border-white/15 dark:text-[#E4E4E7] dark:hover:border-[#D4D4D8] dark:hover:text-[#D4D4D8]"
        :disabled="!agent || Boolean(memoryBusy)"
        @click="runMemory('reindex')"
      >
        <Loader2 v-if="memoryBusy === 'reindex'" class="h-3.5 w-3.5 animate-spin" />
        <RefreshCw v-else class="h-3.5 w-3.5" />{{ $t('vm.0076') }}</button>
      <button
        v-if="SHOW_HUBCTL_BUTTON"
        type="button"
        class="inline-flex items-center gap-1 rounded-full border px-2 py-1 text-[11px] disabled:opacity-50"
        :class="hubctlReady
          ? 'border-[#166534]/40 bg-[#F0FDF4] text-[#166534] dark:border-[#166534]/30 dark:bg-[#166534]/15 dark:text-[#86EFAC]'
          : hubctlError
            ? 'border-[#B42318]/40 bg-[#FEF2F2] text-[#B42318] dark:border-[#B42318]/30 dark:bg-[#B42318]/15 dark:text-[#FCA5A5]'
            : 'border-[#B45309]/40 bg-[#FFFBEB] text-[#B45309] dark:border-[#B45309]/30 dark:bg-[#B45309]/15 dark:text-[#B45309]'"
        :title="hubctlReady ? $t('vm.0081') : $t('vm.0082')"
        :disabled="!agent || repairing"
        @click="repairHubctl"
      >
        <Loader2 v-if="hubctlChecking || repairing" class="h-3.5 w-3.5 animate-spin" />
        <CheckCircle2 v-else-if="hubctlReady" class="h-3.5 w-3.5" />
        <AlertTriangle v-else-if="hubctlError" class="h-3.5 w-3.5" />
        <Wrench v-else class="h-3.5 w-3.5" />
        {{ hubctlChecking ? $t('vm.0077') : repairing ? $t('vm.0078') : hubctlReady ? $t('vm.0079') : $t('vm.0080') }}
      </button>
    </div>

    <div v-if="mode !== 'edit'" class="border-t border-[#EAEAEF] px-3 py-2 dark:border-white/10">
      <div v-if="!draftText.trim()" class="py-6 text-center text-[12px] text-[#8A8A93] dark:text-[#8A8A93]">{{ $t('vm.0083') }}</div>
      <div
        v-else-if="mode === 'preview'"
        class="vm-md max-h-[240px] overflow-y-auto text-[13px] leading-relaxed text-[#111113] dark:text-[#E4E4E7]"
        v-html="previewHtml"
      />
      <div v-else class="max-h-[240px] overflow-y-auto font-mono text-[12px] leading-snug">
        <div
          v-for="(line, index) in diffLines"
          :key="index"
          class="flex gap-1 rounded px-1"
          :class="line.type === 'add'
            ? 'bg-[#F0FDF4] text-[#166534] dark:bg-[#166534]/15 dark:text-[#86EFAC]'
            : line.type === 'del'
              ? 'bg-[#FEF2F2] text-[#B42318] dark:bg-[#B42318]/15 dark:text-[#FCA5A5]'
              : 'text-[#52525B] dark:text-[#8A8A93]'"
        >
          <span class="w-8 shrink-0 select-none text-right text-[10px] text-[#A1A1AA] dark:text-white/20">{{ line.left ?? '' }}</span>
          <span class="w-8 shrink-0 select-none text-right text-[10px] text-[#A1A1AA] dark:text-white/20">{{ line.right ?? '' }}</span>
          <span class="w-3 shrink-0">{{ line.type === 'add' ? '+' : line.type === 'del' ? '-' : ' ' }}</span>
          <span class="whitespace-pre-wrap break-all">{{ line.text || ' ' }}</span>
        </div>
      </div>
      <div v-if="mode === 'diff'" class="mt-1 flex gap-3 text-[11px] text-[#8A8A93] dark:text-[#8A8A93]">
        <span class="text-[#166534] dark:text-[#86EFAC]">+{{ diffStats.added }}</span>
        <span class="text-[#B42318] dark:text-[#FCA5A5]">-{{ diffStats.removed }}</span>
        <span>{{ diffLines.length }}{{ $t('vm.0084') }}</span>
      </div>
    </div>
  </div>
</template>

<style scoped>
.vm-md :deep(.vm-md-h) {
  margin: 0.4rem 0;
  font-weight: 600;
  font-size: 0.95em;
}
.vm-md :deep(.vm-md-p) {
  margin: 0.25rem 0;
}
.vm-md :deep(.vm-md-list) {
  margin: 0.25rem 0;
  padding-left: 1.1rem;
  list-style: disc;
}
.vm-md :deep(.vm-md-code) {
  margin: 0.4rem 0;
  overflow-x: auto;
  border-radius: 0.5rem;
  background: #F4F4F5;
  padding: 0.5rem 0.65rem;
  font-size: 0.9em;
}
.vm-md :deep(.vm-md-inline) {
  border-radius: 0.25rem;
  background: #F4F4F5;
  padding: 0 0.25rem;
  font-size: 0.9em;
}
</style>
