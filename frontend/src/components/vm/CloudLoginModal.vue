<script setup lang="ts">import { t as i18nText } from '@/i18n'

import { computed, ref, watch } from 'vue'
import { useVisibilityPoll } from '@/composables/useVisibilityPoll'
import { confirmDialog } from '@/composables/useConfirm'
import { useOverlayLayer } from '@/components/layout/overlayLayer'
import { X, ExternalLink, RefreshCw, CheckCircle2, Globe, Keyboard, RotateCcw, Trash2, Eye, EyeOff } from 'lucide-vue-next'
import { extractCredentialTargetHost } from '@/utils/credentialCard'
import { cloudLoginApi } from '@/api/cloud-login'
import { ApiError } from '@/api/client'
import type { AgentOut, CloudLoginStatusOut } from '@/types/muse'

const props = defineProps<{
  agent: AgentOut | null
  mode?: 'login' | 'browse'
  startUrl?: string
}>()

const emit = defineEmits<{
  (e: 'close'): void
  (e: 'captured', msg: string): void
}>()
const credentialHost = computed(() => extractCredentialTargetHost(props.startUrl))
const maskQuickInput = ref(false)
const dialogRoot = ref<HTMLElement | null>(null)
useOverlayLayer({ isOpen: () => Boolean(props.agent), root: () => dialogRoot.value, dismiss: () => { void handleClose() } })

const loading = ref(false)
const refreshing = ref(false)
const sendingText = ref(false)
const quickInput = ref('')
const errorMsg = ref('')
const session = ref<CloudLoginStatusOut | null>(null)
const pollActive = ref(false)
useVisibilityPoll(pollStatus, () => (props.mode === 'browse' ? 5000 : 2000), () => Boolean(props.agent) && pollActive.value)

async function sendQuickText(pressEnter = false) {
  const val = quickInput.value
  if (!props.agent || !val || sendingText.value) return
  sendingText.value = true
  errorMsg.value = ''
  try {
    await cloudLoginApi.typeText(props.agent.id, val, pressEnter)
    quickInput.value = ''
  } catch (err) {
    errorMsg.value = err instanceof ApiError ? err.message : i18nText("vm.0024")
  } finally {
    sendingText.value = false
  }
}

function clearPoll() {
  pollActive.value = false
}

async function startBrowser(resetProfile = false) {
  if (!props.agent || loading.value) return
  if (resetProfile && !await confirmDialog(i18nText("vm.0025"))) return
  loading.value = true
  errorMsg.value = ''
  clearPoll()
  session.value = null
  try {
    session.value = await cloudLoginApi.start(props.agent.id, props.mode || 'login', resetProfile, props.startUrl)
    pollActive.value = true
  } catch (err) {
    errorMsg.value = err instanceof ApiError ? err.message : i18nText("vm.0026")
  } finally {
    loading.value = false
  }
}

async function pollStatus() {
  if (!props.agent) return
  try {
    const st = await cloudLoginApi.status(props.agent.id)
    session.value = st
    if (st.status === 'captured' && props.mode !== 'browse') {
      clearPoll()
      emit('captured', st.message || i18nText("vm.0027", { 0: props.agent.handle }))
      window.setTimeout(() => emit('close'), 900)
    } else if (st.status === 'failed' || st.status === 'closed') {
      clearPoll()
    }
  } catch {
    // ignore transient poll errors
  }
}

async function handleClose() {
  if (loading.value || refreshing.value || sendingText.value) return
  clearPoll()
  if (props.agent && session.value?.active) {
    await cloudLoginApi.stop(props.agent.id).catch(() => {})
  }
  session.value = null
  quickInput.value = ''
  maskQuickInput.value = false
  emit('close')
}

async function handleSilentRefresh() {
  if (!props.agent) return
  refreshing.value = true
  errorMsg.value = ''
  try {
    await cloudLoginApi.refresh(props.agent.id)
    clearPoll()
    emit('captured', i18nText("vm.0028", { 0: props.agent.handle }))
    emit('close')
  } catch (err) {
    errorMsg.value = err instanceof ApiError ? err.message : i18nText("vm.0029")
  } finally {
    refreshing.value = false
  }
}

watch(
  () => [props.agent?.id, props.mode, props.startUrl] as const,
  ([id]) => {
    clearPoll()
    session.value = null
    errorMsg.value = ''
    quickInput.value = ''
    maskQuickInput.value = false
    if (id) startBrowser()
  },
  { immediate: true },
)
</script>

<template>
<div v-if="agent" ref="dialogRoot" role="dialog" aria-modal="true" :aria-label="$t('agents.0028')" class="fixed inset-0 bg-black/40 backdrop-blur-[2px] flex items-center justify-center p-0 sm:p-3 z-50 animate-fade" @click.self="handleClose">
    <div class="w-full max-w-[1160px] h-[100dvh] sm:h-[88vh] rounded-none sm:rounded-2xl bg-white shadow-2xl border-0 sm:border border-[#EAEAEF] flex flex-col overflow-hidden animate-popover">
      <div class="px-5 py-3 border-b border-[#EAEAEF] flex items-center justify-between gap-3 shrink-0">
        <div class="flex items-center gap-2.5 min-w-0">
          <div class="w-8 h-8 rounded-lg bg-[#F4F4F6] text-[#18181B] flex items-center justify-center shrink-0">
            <Globe class="w-4 h-4" />
          </div>
          <div class="min-w-0">
            <h2 class="text-[14px] font-semibold text-[#111113] truncate">
              {{ credentialHost ? $t('vm.0239', { host: credentialHost }) : (mode === 'browse' ? $t('vm.0030') : $t('vm.0031')) }} · @{{ agent.handle }}（{{ agent.display_name }}）
            </h2>
            <p class="text-[11px] text-[#8A8A93] truncate">
              {{ session?.message || $t('vm.0032') }}
            </p>
          </div>
        </div>
        <div class="flex items-center gap-1.5 sm:gap-2 shrink-0 text-xs flex-wrap justify-end">
          <button
            :disabled="loading"
            :title="$t('vm.0222')"
            class="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-md border border-[#EAEAEF] text-[#111113] hover:bg-[#F4F4F5] disabled:opacity-60"
            @click="startBrowser(false)"
          >
            <RotateCcw class="w-3.5 h-3.5" />{{ $t('vm.0033') }}</button>
          <button
            v-if="session?.has_profile"
            :disabled="loading"
            :title="$t('vm.0223')"
            class="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-md border border-[#FECACA] text-[#B42318] hover:bg-[#FEF2F2] disabled:opacity-60"
            @click="startBrowser(true)"
          >
            <Trash2 class="w-3.5 h-3.5" />{{ $t('vm.0034') }}</button>
          <button
            v-if="session?.has_profile"
            :disabled="refreshing"
            class="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-md border border-[#EAEAEF] text-[#111113] hover:bg-[#F4F4F5] disabled:opacity-60"
            @click="handleSilentRefresh"
          >
            <RefreshCw class="w-3.5 h-3.5" :class="{ 'animate-spin': refreshing }" />{{ $t('vm.0035') }}</button>
          <a
            v-if="session?.vnc_url"
            :href="session.vnc_url"
            target="_blank"
            rel="noopener"
            class="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-md border border-[#EAEAEF] text-[#18181B] hover:bg-[#F4F4F6]"
          >
            <ExternalLink class="w-3.5 h-3.5" />{{ $t('vm.0036') }}</a>
          <button
            class="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-md bg-[#F4F4F5] hover:bg-[#EAEAEF] text-[#52525B]"
            @click="handleClose"
          >
            <X class="w-3.5 h-3.5" />{{ $t('vm.0037') }}</button>
        </div>
      </div>

      <!-- 中文输入法无痛远程输入条（先点下方输入框，再在这里输入/粘贴填入） -->
      <div
        v-if="session?.vnc_url && session?.status !== 'captured'"
        class="px-5 py-2 bg-[#F7F7F8] border-b border-[#EAEAEF] flex items-center gap-2 text-xs shrink-0"
      >
        <Keyboard class="w-4 h-4 text-[#18181B] shrink-0" />
        <span class="text-[#52525B] shrink-0 hidden sm:inline">{{ $t('vm.0038') }}</span>
        <input
          v-model="quickInput"
          :type="maskQuickInput ? 'password' : 'text'"
          :placeholder="$t('vm.0224')"
          class="flex-1 min-w-0 px-3 py-1.5 rounded-md border border-[#EAEAEF] bg-white text-[16px] sm:text-xs focus:outline-none focus:border-[#18181B]"
          @keydown.enter.prevent="sendQuickText(false)"
        />
        <button
          type="button"
          :aria-label="maskQuickInput ? $t('vm.0241') : $t('vm.0240')"
          :title="maskQuickInput ? $t('vm.0241') : $t('vm.0240')"
          class="inline-flex items-center justify-center w-8 h-8 rounded-md border border-[#EAEAEF] text-[#52525B] hover:bg-[#F4F4F5] shrink-0"
          @click="maskQuickInput = !maskQuickInput"
        >
          <Eye v-if="maskQuickInput" class="w-3.5 h-3.5" />
          <EyeOff v-else class="w-3.5 h-3.5" />
        </button>
        <button
          :disabled="sendingText || !quickInput"
          class="px-3 py-1.5 rounded-md bg-[#18181B] hover:bg-[#2A2A2E] disabled:opacity-50 text-white font-medium shrink-0"
          @click="sendQuickText(false)"
        >
          {{ sendingText ? $t('vm.0039') : $t('vm.0040') }}
        </button>
        <button
          :disabled="sendingText || !quickInput"
          class="px-2.5 py-1.5 rounded-md border border-[#18181B] text-[#18181B] hover:bg-[#F4F4F6] disabled:opacity-50 font-medium shrink-0"
          @click="sendQuickText(true)"
        >{{ $t('vm.0041') }}</button>
      </div>

      <div class="flex-1 bg-[#141416] relative overflow-hidden flex items-center justify-center">
        <div v-if="session?.status === 'captured'" class="text-center text-white space-y-2 p-6">
          <CheckCircle2 class="w-12 h-12 text-[#166534] mx-auto" />
          <p class="text-base font-semibold">{{ $t('vm.0042') }}</p>
          <p class="text-xs text-white/70">{{ $t('vm.0043') }}</p>
        </div>
        <div v-else-if="errorMsg" class="max-w-md bg-white rounded-xl p-5 text-center space-y-3">
          <p class="text-sm font-medium text-[#B42318]">{{ errorMsg }}</p>
          <div class="flex justify-center gap-2">
            <button class="px-3.5 py-1.5 rounded-md bg-[#18181B] text-white text-xs" @click="startBrowser(false)">{{ $t('vm.0033') }}</button>
            <button class="px-3.5 py-1.5 rounded-md border border-[#EAEAEF] text-[#52525B] text-xs" @click="handleClose">{{ $t('vm.0037') }}</button>
          </div>
        </div>
        <div v-else-if="!loading && (session?.status === 'closed' || session?.status === 'failed')" class="max-w-md bg-white rounded-xl p-5 text-center space-y-3">
          <p class="text-sm font-medium text-[#111113]">{{ session?.message || $t('vm.0044') }}</p>
          <div class="flex justify-center gap-2">
            <button class="px-3.5 py-1.5 rounded-md bg-[#18181B] text-white text-xs font-medium" @click="startBrowser(false)">{{ $t('vm.0045') }}</button>
            <button class="px-3.5 py-1.5 rounded-md border border-[#FECACA] text-[#B42318] text-xs font-medium" @click="startBrowser(true)">{{ $t('vm.0046') }}</button>
          </div>
        </div>
        <div v-else-if="loading || !session?.vnc_url" class="text-white/80 text-xs flex items-center gap-2">
          <RefreshCw class="w-4 h-4 animate-spin" />{{ $t('vm.0047') }}</div>
        <iframe v-else :src="session.vnc_url" class="w-full h-full border-0 bg-white" allow="clipboard-read; clipboard-write" />
      </div>
    </div>
  </div>
</template>
