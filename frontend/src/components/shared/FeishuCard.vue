<script setup lang="ts">import { t as i18nText } from '@/i18n'

import { computed, ref } from 'vue'
import {
  ExternalLink, ShieldAlert, ShieldCheck, CheckCircle2, XCircle, Clock, Terminal, Sparkles, ChevronDown, BellRing,
} from 'lucide-vue-next'
import type { InteractionOut, TaskOut } from '@/types/muse'
import { extractCredentialTargetHost, isCredentialCardUrl } from '@/utils/credentialCard'

const props = defineProps<{
  interaction?: InteractionOut
  task?: TaskOut
  assigneeHandle?: string
}>()

const emit = defineEmits<{
  (e: 'respond', payload: { id: number; action: 'approve' | 'reject' | 'continue' | 'decide'; choice_id?: string; note?: string; pin?: string }): void
  (e: 'openCloud', payload: { agentId: number; url: string }): void
}>()

const pinInput = ref('')
const noteInput = ref('')
const showExtra = ref(false)
const submitting = ref(false)
const targetHost = computed(() => extractCredentialTargetHost(props.interaction?.action_url))

function openCredentialCardInCloud() {
  if (!props.interaction?.action_url) return
  emit('openCloud', { agentId: props.interaction.agent_id, url: props.interaction.action_url })
}

const taskStatusMeta = computed(() => {
  const s = props.task?.status
  const map: Record<string, { label: string; rail: string; pill: string; bar: string; stage: number }> = {
    pending: { label: i18nText("common.0001"), rail: 'from-[#18181B] to-[#3F3F46]', pill: 'bg-[#EEF2FF] text-[#4338CA]', bar: 'from-[#18181B] to-[#3F3F46]', stage: 1 },
    running: { label: i18nText("agents.0053"), rail: 'from-[#3F3F46] to-[#18181B]', pill: 'bg-[#E6F4FF] text-[#0958D9]', bar: 'from-[#3F3F46] to-[#18181B]', stage: 2 },
    waiting_human: { label: i18nText(props.task?.review_mode === 'human' ? "tasks.0336" : "tasks.0414"), rail: 'from-[#F59E0B] to-[#F97316]', pill: 'bg-[#FFF7E6] text-[#D46B08]', bar: 'from-[#F59E0B] to-[#F97316]', stage: 2 },
    done: { label: i18nText("common.0003"), rail: 'from-[#10B981] to-[#2EA121]', pill: 'bg-[#E8F8E5] text-[#237804]', bar: 'from-[#10B981] to-[#2EA121]', stage: 4 },
    failed: { label: i18nText("common.0004"), rail: 'from-[#F54A45] to-[#E11D48]', pill: 'bg-[#FEECEB] text-[#CF1322]', bar: 'from-[#F54A45] to-[#E11D48]', stage: 3 },
    cancelled: { label: i18nText("common.0005"), rail: 'from-[#9CA3AF] to-[#6B7280]', pill: 'bg-[#F2F3F5] text-[#646A73]', bar: 'from-[#9CA3AF] to-[#6B7280]', stage: 1 },
  }
  return map[s || 'pending'] || map.pending
})

const priorityLabel = computed(() => {
  const map: Record<string, string> = { low: i18nText("common.0006"), normal: i18nText("common.0007"), high: i18nText("common.0008"), urgent: i18nText("common.0009") }
  return map[props.task?.priority || 'normal'] || i18nText("common.0007")
})

const parsedDetails = computed(() => {
  const raw = props.interaction?.description || ''
  const idx = raw.indexOf('\n')
  if (idx === -1) return { lead: raw, detail: '' }
  return { lead: raw.slice(0, idx).trim(), detail: raw.slice(idx + 1).trim() }
})

async function submitDecision(action: 'approve' | 'reject' | 'continue' | 'decide', choiceId?: string) {
  if (!props.interaction || submitting.value) return
  submitting.value = true
  try {
    emit('respond', {
      id: props.interaction.id,
      action,
      choice_id: choiceId,
      note: noteInput.value.trim() || undefined,
      pin: pinInput.value.trim() || undefined,
    })
  } finally {
    window.setTimeout(() => {
      submitting.value = false
    }, 350)
  }
}

function isDenyChoice(kind?: string | null, choiceId?: string): boolean {
  const key = (kind || choiceId || '').toLowerCase()
  return key.startsWith('deny') || key.startsWith('reject') || key === 'no'
}

function statusText(status: InteractionOut['status']): string {
  const map: Record<InteractionOut['status'], string> = {
    pending: i18nText("common.0010"),
    approved: i18nText("common.0011"),
    rejected: i18nText("common.0012"),
    continued: i18nText("common.0013"),
    expired: i18nText("common.0014"),
  }
  return map[status] || status
}
</script>

<template>
  <div
    v-if="task"
    class="rounded-2xl border border-[#E5E5EA] bg-white overflow-hidden shadow-[0_1px_3px_rgba(0,0,0,0.04)] max-w-[480px]"
  >
    <div class="px-4 py-2.5 bg-[#FAFAFB] border-b border-[#F1F1F3] flex items-center justify-between gap-2">
      <div class="flex items-center gap-2 min-w-0">
        <span class="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-md bg-[#ECECEF] text-[#3F3F46] font-mono text-[10px] font-medium shrink-0">
          <Sparkles class="w-2.5 h-2.5" />
          #{{ task.id }}
        </span>
        <span class="text-[13px] font-semibold text-[#111113] truncate">{{ task.title }}</span>
      </div>
      <span class="px-2 py-0.5 rounded-full text-[11px] font-medium shrink-0" :class="taskStatusMeta.pill">
        {{ taskStatusMeta.label }}
      </span>
    </div>

    <div class="px-4 py-3 space-y-2.5 text-xs">
      <div class="rounded-xl bg-[#F7F7F8] px-3 py-2 flex items-start gap-2">
        <Terminal class="w-3.5 h-3.5 text-[#6E6E77] shrink-0 mt-0.5" />
        <p class="text-[#3F3F46] whitespace-pre-wrap leading-relaxed break-words flex-1">
          {{ task.current_step || task.instruction }}
        </p>
      </div>

      <div class="space-y-1.5">
        <div class="flex items-center gap-2">
          <div class="flex-1 h-1.5 rounded-full bg-[#ECECEF] overflow-hidden">
            <div class="h-full rounded-full bg-[#18181B] transition-all duration-500" :style="{ width: `${Math.max(6, task.progress)}%` }" />
          </div>
          <span class="font-mono tabular-nums text-[11px] font-medium text-[#111113] w-9 text-right shrink-0">{{ task.progress }}%</span>
        </div>
        <div class="flex items-center justify-between text-[11px] text-[#8A8A93]">
          <span>{{ $t('common.0015') }}{{ assigneeHandle ? `@${assigneeHandle}` : $t('common.0016') }}</span>
          <span>{{ $t('common.0017') }}{{ priorityLabel }}</span>
        </div>
      </div>
    </div>
  </div>

  <div
    v-else-if="interaction"
    class="rounded-2xl border border-[#E5E5EA] bg-white overflow-hidden shadow-[0_1px_3px_rgba(0,0,0,0.04)] max-w-[480px]"
  >
    <div class="px-4 py-2.5 bg-[#FAFAFB] border-b border-[#F1F1F3] text-xs font-medium text-[#111113] flex items-center justify-between gap-2 whitespace-nowrap">
      <span class="inline-flex items-center gap-1.5 truncate">
        <ShieldAlert v-if="interaction.kind === 'muse_native_approval'" class="w-3.5 h-3.5 text-[#D97706] shrink-0" />
        <BellRing v-else-if="interaction.kind === 'external_action'" class="w-3.5 h-3.5 text-[#2563EB] shrink-0" />
        <ShieldCheck v-else class="w-3.5 h-3.5 text-[#111113] shrink-0" />
        <span>
          {{
            interaction.kind === 'muse_native_approval'
              ? $t('common.0018')
              : interaction.kind === 'approval'
                ? $t('common.0019')
                : $t('common.0020')
          }}
        </span>
      </span>
      <span class="px-2 py-0.5 rounded-full bg-[#ECECEF] text-[#52525B] text-[10.5px] font-medium shrink-0">
        {{ statusText(interaction.status) }}
      </span>
    </div>

    <div class="p-4 space-y-2.5 text-[13px]">
      <div class="font-semibold text-[#111113] leading-snug">{{ interaction.title }}</div>
      <span v-if="targetHost" class="inline-flex max-w-full items-center rounded-md bg-[#F4F4F5] px-1.5 py-0.5 font-mono text-[11px] text-[#52525B]">
        <span class="truncate">{{ $t('common.10474', { host: targetHost }) }}</span>
      </span>
      <p v-if="parsedDetails.lead" class="text-[#52525B] whitespace-pre-wrap leading-relaxed text-xs">
        {{ parsedDetails.lead }}
      </p>
      <pre
        v-if="parsedDetails.detail"
        class="rounded-xl bg-[#141519] text-[#E4E4E7] px-3 py-2 text-[11px] font-mono overflow-x-auto max-h-36 feishu-scroll leading-relaxed whitespace-pre-wrap break-all"
      >{{ parsedDetails.detail }}</pre>

      <a
        v-if="interaction.action_url"
        :href="interaction.action_url"
        target="_blank"
        rel="noopener noreferrer"
        class="inline-flex items-center gap-1 text-xs text-[#2563EB] hover:underline"
      >
        <span>{{ $t('common.0021') }}</span>
        <ExternalLink class="w-3 h-3" />
      </a>
      <button
        v-if="interaction.kind === 'external_action' && isCredentialCardUrl(interaction.action_url)"
        type="button"
        class="ml-3 inline-flex items-center gap-1 text-xs text-[#2563EB] hover:underline"
        @click="openCredentialCardInCloud"
      >{{ $t('common.10473') }}</button>

      <template v-if="interaction.status === 'pending'">
        <div v-if="interaction.kind === 'muse_native_approval'" class="flex flex-wrap items-center gap-2 pt-1 text-xs">
          <button
            v-for="opt in interaction.choices"
            :key="opt.choice_id"
            :disabled="submitting"
            class="h-8 px-3.5 rounded-xl font-medium whitespace-nowrap transition disabled:opacity-50 disabled:cursor-not-allowed pressable"
            :class="
              isDenyChoice(opt.kind, opt.choice_id)
                ? 'border border-[#E4E4E8] text-[#6E6E77] hover:text-[#DC2626] hover:border-[#FCA5A5]'
                : 'bg-[#18181B] hover:bg-[#27272A] text-white'
            "
            @click="submitDecision('decide', opt.choice_id)"
          >
            {{ opt.label }}
          </button>
          <button
            type="button"
            class="ml-auto inline-flex items-center gap-0.5 text-[11px] text-[#8A8A93] hover:text-[#111113]"
            @click="showExtra = !showExtra"
          >{{ $t('common.0022') }}<ChevronDown class="w-3 h-3 transition-transform" :class="{ 'rotate-180': showExtra }" />
          </button>
        </div>

        <div v-else-if="interaction.kind === 'approval'" class="flex flex-wrap items-center gap-2 pt-1 text-xs">
          <button
            :disabled="submitting"
            class="h-8 px-3.5 rounded-xl bg-[#18181B] hover:bg-[#27272A] text-white font-medium whitespace-nowrap transition disabled:opacity-50 disabled:cursor-not-allowed pressable"
            @click="submitDecision('approve')"
          >{{ $t('common.0023') }}</button>
          <button
            :disabled="submitting"
            class="h-8 px-3.5 rounded-xl border border-[#E4E4E8] text-[#6E6E77] hover:text-[#DC2626] hover:border-[#FCA5A5] whitespace-nowrap transition disabled:opacity-50 disabled:cursor-not-allowed pressable"
            @click="submitDecision('reject')"
          >{{ $t('common.0024') }}</button>
          <button
            type="button"
            class="ml-auto inline-flex items-center gap-0.5 text-[11px] text-[#8A8A93] hover:text-[#111113]"
            @click="showExtra = !showExtra"
          >{{ $t('common.0025') }}<ChevronDown class="w-3 h-3 transition-transform" :class="{ 'rotate-180': showExtra }" />
          </button>
        </div>

        <div v-else class="flex flex-wrap items-center gap-2 pt-1 text-xs">
          <button
            :disabled="submitting"
            class="h-8 px-3.5 rounded-xl bg-[#18181B] hover:bg-[#27272A] text-white font-medium whitespace-nowrap transition disabled:opacity-50 disabled:cursor-not-allowed pressable"
            @click="submitDecision('continue')"
          >{{ $t('common.0026') }}</button>
          <button
            :disabled="submitting"
            class="h-8 px-3.5 rounded-xl border border-[#E4E4E8] text-[#6E6E77] hover:text-[#DC2626] hover:border-[#FCA5A5] whitespace-nowrap transition disabled:opacity-50 disabled:cursor-not-allowed pressable"
            @click="submitDecision('reject')"
          >{{ $t('common.10475') }}</button>
        </div>

        <div v-if="showExtra" class="grid grid-cols-1 sm:grid-cols-2 gap-2 pt-1">
          <input
            v-model="noteInput"
            type="text"
            :placeholder="$t('common.10442')"
            class="px-2.5 py-1.5 text-xs rounded-xl border border-[#E4E4E8] focus:outline-none focus:border-[#18181B]"
          />
          <input
            v-if="interaction.kind === 'muse_native_approval'"
            v-model="pinInput"
            type="password"
            :placeholder="$t('common.10443')"
            class="px-2.5 py-1.5 text-xs rounded-lg border border-[#DEE0E3] focus:outline-none focus:border-[#18181B]"
          />
        </div>
      </template>

      <!-- 签章感审计回执条 -->
      <div
        v-else
        class="rounded-lg px-2.5 py-1.5 text-xs flex items-center gap-1.5"
        :class="
          interaction.status === 'rejected'
            ? 'bg-[#FEECEB] text-[#CF1322]'
            : interaction.status === 'expired'
              ? 'bg-[#F4F4F5] text-[#52525B]'
              : 'bg-[#E8F8E5] text-[#237804]'
        "
      >
        <XCircle v-if="interaction.status === 'rejected'" class="w-3.5 h-3.5 shrink-0" />
        <Clock v-else-if="interaction.status === 'expired'" class="w-3.5 h-3.5 shrink-0" />
        <CheckCircle2 v-else class="w-3.5 h-3.5 shrink-0" />
        <span class="font-medium">
          {{ interaction.resolved_by || $t('common.0027') }} · {{ statusText(interaction.status) }}
          <template v-if="interaction.decision_choice">（{{ interaction.decision_choice }}）</template>
          <template v-if="interaction.decision_note"> · {{ interaction.decision_note }}</template>
        </span>
      </div>
    </div>
  </div>
</template>
