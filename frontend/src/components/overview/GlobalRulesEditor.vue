<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { AlertTriangle, Loader2, RefreshCw, Save, ScrollText, Undo2 } from 'lucide-vue-next'
import { rulesApi } from '@/api/rules'
import { ApiError } from '@/api/client'
import { t as i18nText } from '@/i18n'
import { parseUtcIso } from '@/utils/chatTime'

const emit = defineEmits<{
  (e: 'toast', payload: { text: string; tone: 'info' | 'success' | 'error' }): void
}>()

const draft = ref('')
const savedContent = ref('')
const updatedAt = ref<string | null>(null)
const updatedBy = ref<string | null>(null)
const version = ref(0)
const loading = ref(false)
const saving = ref(false)
const loadError = ref('')
const dirty = computed(() => draft.value !== savedContent.value)

function formatTimestamp(value: string | null): string {
  if (!value) return ''
  const date = parseUtcIso(value)
  if (!date) return value
  const pad = (part: number) => String(part).padStart(2, '0')
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`
}

async function load() {
  loading.value = true
  loadError.value = ''
  try {
    const rules = await rulesApi.getGlobal()
    draft.value = rules.content
    savedContent.value = rules.content
    updatedAt.value = rules.updatedAt
    updatedBy.value = rules.updatedBy
    version.value = rules.version
  } catch (err) {
    loadError.value = err instanceof ApiError ? err.message : i18nText('layout.0152')
  } finally {
    loading.value = false
  }
}

async function save() {
  if (!dirty.value || saving.value) return
  saving.value = true
  try {
    const rules = await rulesApi.saveGlobal(draft.value, version.value)
    draft.value = rules.content
    savedContent.value = rules.content
    updatedAt.value = rules.updatedAt
    updatedBy.value = rules.updatedBy
    version.value = rules.version
    emit('toast', { text: i18nText('layout.0151'), tone: 'success' })
  } catch (err) {
    // Keep the draft untouched on failure: a false "saved" state would hide
    // that the rules never took effect.
    emit('toast', {
      // 409: someone else saved first. Draft stays; refresh to get the new
      // version, then re-apply.
      text: err instanceof ApiError && err.status === 409
        ? i18nText('layout.0160')
        : err instanceof ApiError ? err.message : i18nText('layout.0153'),
      tone: 'error',
    })
  } finally {
    saving.value = false
  }
}

function discard() {
  draft.value = savedContent.value
}

onMounted(load)
</script>

<template>
  <section class="rounded-2xl bg-white border border-[#EAEAEF] overflow-hidden">
    <div class="px-4 py-3 border-b border-[#F1F1F3] flex items-center justify-between gap-2">
      <span class="text-[13px] font-semibold text-[#111113] inline-flex items-center gap-1.5">
        <ScrollText class="w-4 h-4 text-[#52525B]" />{{ $t('layout.0147') }}
      </span>
      <span class="text-[11px] text-[#8A8A93] truncate">{{ $t('layout.0148') }}</span>
    </div>

    <div v-if="loading" class="py-10 flex items-center justify-center gap-2 text-xs text-[#8A8A93]">
      <Loader2 class="w-4 h-4 animate-spin" />{{ $t('layout.0134') }}
    </div>

    <div
      v-else-if="loadError"
      role="alert"
      class="m-4 space-y-2 rounded-xl border border-[#B42318]/40 bg-[#FEF2F2] p-3 text-xs text-[#B42318] dark:border-[#B42318]/30 dark:bg-[#B42318]/15 dark:text-[#FCA5A5]"
    >
      <div class="flex items-center gap-1.5 font-semibold">
        <AlertTriangle class="h-4 w-4 shrink-0" />{{ $t('layout.0152') }}
      </div>
      <p class="whitespace-pre-wrap break-words leading-relaxed">{{ loadError }}</p>
      <button
        type="button"
        class="min-h-10 sm:min-h-0 inline-flex items-center gap-1 rounded-lg border border-[#B42318]/40 px-2 py-1 text-[11px] font-medium dark:border-[#FCA5A5]/40"
        @click="load"
      >
        <RefreshCw class="h-3.5 w-3.5" />{{ $t('layout.0090') }}
      </button>
    </div>

    <div v-else class="p-4 space-y-3">
      <textarea
        v-model="draft"
        data-testid="global-rules-textarea"
        rows="10"
        :disabled="saving"
        :placeholder="$t('layout.0158')"
        class="w-full resize-y rounded-xl border border-[#E4E4E8] bg-[#FAFAFB] px-3 py-2.5 font-mono text-[12px] leading-relaxed text-[#111113] outline-none transition-colors placeholder:text-[#8A8A93] focus:border-[#18181B] focus:bg-white disabled:cursor-not-allowed disabled:opacity-60"
      />
      <div class="flex flex-wrap items-center gap-2">
        <span class="text-[11px] tabular-nums" :class="dirty ? 'text-[#92400E]' : 'text-[#8A8A93]'">
          {{ dirty ? $t('layout.0154') : $t('layout.0155') }} · {{ $t('layout.0157', { 0: draft.length }) }}
        </span>
        <span v-if="updatedAt" class="text-[11px] text-[#8A8A93]">
          {{ $t('layout.0087', { 0: formatTimestamp(updatedAt) }) }}<template v-if="updatedBy"> · {{ updatedBy }}</template>
        </span>
        <span class="ml-auto inline-flex items-center gap-2">
          <button
            v-if="dirty"
            type="button"
            data-testid="global-rules-discard"
            class="min-h-10 sm:min-h-0 inline-flex items-center gap-1 rounded-xl border border-[#E4E4E8] bg-white px-3 py-1.5 text-xs font-medium text-[#52525B] hover:border-[#C7C7D1] hover:text-[#111113] pressable disabled:cursor-not-allowed disabled:opacity-50"
            :disabled="saving"
            @click="discard"
          >
            <Undo2 class="w-3.5 h-3.5" />{{ $t('layout.0156') }}
          </button>
          <button
            type="button"
            data-testid="global-rules-save"
            class="min-h-10 sm:min-h-0 inline-flex items-center gap-1 rounded-xl bg-[#18181B] px-3 py-1.5 text-xs font-medium text-white hover:bg-[#27272A] pressable disabled:cursor-not-allowed disabled:opacity-50"
            :disabled="!dirty || saving"
            @click="save"
          >
            <Loader2 v-if="saving" class="w-3.5 h-3.5 animate-spin" />
            <Save v-else class="w-3.5 h-3.5" />
            {{ saving ? $t('layout.0150') : $t('layout.0149') }}
          </button>
        </span>
      </div>
    </div>
  </section>
</template>
