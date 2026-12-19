<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { KeyRound, Monitor, RefreshCw, WifiOff } from 'lucide-vue-next'
import VmHeaderBar from '@/components/vm/VmHeaderBar.vue'
import VmMobileToolbar from '@/components/vm/VmMobileToolbar.vue'
import VmSideChatPane from '@/components/vm/VmSideChatPane.vue'
import { useVmScreenSession } from '@/components/vm/useVmScreenSession'
import { useVisualViewport } from '@/composables/useVisualViewport'
import { useOverlayLayer } from '@/components/layout/overlayLayer'
import type { AgentOut } from '@/types/muse'

const props = defineProps<{
  agent: AgentOut | null
  directAgents: AgentOut[]
  ownerName: string
}>()

const emit = defineEmits<{
  (e: 'close'): void
  (e: 'switchAgent', agent: AgentOut): void
  (e: 'toast', payload: { text: string; tone: 'info' | 'success' | 'error' }): void
  (e: 'relogin'): void
}>()

const showChatDesktop = ref(true)
const mobilePane = ref<'screen' | 'chat'>('screen')
const previewUrl = ref<string | null>(null)
const modalRef = ref<HTMLElement | null>(null)

const {
  busy,
  connectVm,
  errorMsg,
  iframeEl,
  iframeKey,
  isUserControl,
  loading,
  onRelease,
  onTakeover,
  recycled,
  session,
  wakeVm,
  waking,
} = useVmScreenSession({ agent: () => props.agent, onToast: (toast) => emit('toast', toast) })

const { keyboardOpen, viewportHeight, viewportTop } = useVisualViewport()
const modalStyle = computed(() =>
  keyboardOpen.value ? { height: `${viewportHeight.value}px`, top: `${viewportTop.value}px`, bottom: 'auto' } : {},
)
const errorKind = computed<'auth' | 'offline'>(() =>
  /\u767b\u5f55\u5df2\u5931\u6548|expired|unauthorized|re-authenticate|login required|401|403/i.test(errorMsg.value) ? 'auth' : 'offline',
)

function onToolbarToggleChat() {
  if (window.innerWidth < 1024) mobilePane.value = mobilePane.value === 'chat' ? 'screen' : 'chat'
  else showChatDesktop.value = !showChatDesktop.value
}

useOverlayLayer({
  isOpen: () => Boolean(props.agent),
  root: () => modalRef.value,
  dismiss: () => emit('close'),
})

watch(
  () => props.agent?.id,
  () => {
    mobilePane.value = 'screen'
    previewUrl.value = null
  },
)

defineExpose({ wakeVm, connectVm })
</script>

<template>
  <div
    v-if="agent"
    ref="modalRef"
    role="dialog"
    aria-modal="true"
    :aria-label="$t('vm.0237')"
    class="fixed inset-0 bg-black/65 backdrop-blur-[2px] flex items-center justify-center p-0 sm:p-2.5 z-50 animate-fade"
    :style="modalStyle"
  >
    <div
      class="w-full max-w-[1440px] h-[100dvh] sm:h-[92vh] rounded-none sm:rounded-2xl bg-white shadow-2xl border-0 sm:border border-[#EAEAEF] flex flex-col overflow-hidden animate-popover"
      :style="keyboardOpen ? { height: '100%' } : undefined"
    >
      <VmHeaderBar
        :agent="agent"
        :direct-agents="directAgents"
        :session="session"
        :is-user-control="isUserControl"
        :busy="busy"
        :loading="loading"
        :show-chat-desktop="showChatDesktop"
        @close="emit('close')"
        @switch-agent="emit('switchAgent', $event)"
        @takeover="onTakeover"
        @release="onRelease(false)"
        @toggle-chat="showChatDesktop = !showChatDesktop"
        @reconnect="connectVm(session?.task_id || undefined)"
        @close-browser="onRelease(true)"
      />
      <div class="lg:hidden h-11 shrink-0 flex items-center p-0.5 bg-[#F4F4F5] border-b border-[#EAEAEF]">
        <button type="button" :aria-pressed="mobilePane === 'screen'" class="flex-1 h-10 rounded-md text-[12px] transition" :class="mobilePane === 'screen' ? 'bg-white text-[#18181B] font-semibold shadow-sm' : 'text-[#52525B]'" @click="mobilePane = 'screen'">{{ $t('vm.0158') }}</button>
        <button type="button" :aria-pressed="mobilePane === 'chat'" class="flex-1 h-10 rounded-md text-[12px] transition" :class="mobilePane === 'chat' ? 'bg-white text-[#18181B] font-semibold shadow-sm' : 'text-[#52525B]'" @click="mobilePane = 'chat'">{{ $t('vm.0159') }}</button>
      </div>

      <div class="flex-1 min-h-0 flex overflow-hidden relative">
        <!-- 左侧：多浏览器窗口切换条 + VM 实时画面（始终保活不掉线） -->
        <div class="flex-1 min-w-0 flex flex-col min-h-0 flex">
          <div v-if="(session?.tasks?.length || 0) > 1" class="px-3 sm:px-4 py-1.5 bg-[#F4F4F6] border-b border-[#EAEAEF] flex items-center gap-1.5 overflow-x-auto text-xs shrink-0">
            <span class="text-[11px] text-[#52525B] font-medium shrink-0">{{ $t('vm.0148') }}{{ session!.tasks!.length }})：</span>
            <button
              v-for="(t, idx) in session!.tasks"
              :key="t.task_id"
              type="button"
              :disabled="loading"
              class="px-2.5 py-1 rounded-full text-[11px] border transition shrink-0 max-w-[220px] truncate"
              :class="t.task_id === session?.task_id ? 'bg-[#18181B] border-[#18181B] text-white font-medium shadow-sm' : 'bg-white border-[#EAEAEF] text-[#111113] hover:border-[#18181B]'"
              @click="connectVm(t.task_id)"
            >
              {{ t.owner_kind === 'main_agent' ? 'AI' : $t('vm.0149') }} · {{ t.page_title || t.domain || $t('vm.0150', { 0: idx + 1 }) }}
            </button>
          </div>
          <div class="flex-1 bg-[#111113] relative overflow-hidden flex items-center justify-center">
            <div v-if="recycled" class="max-w-md bg-white rounded-xl p-5 text-center space-y-3 shadow-lg">
              <div class="w-11 h-11 mx-auto rounded-full bg-[#F4F4F6] text-[#18181B] flex items-center justify-center">
                <Monitor class="w-5 h-5" />
              </div>
              <p class="text-sm font-semibold text-[#111113]">{{ $t('vm.0160') }}</p>
              <p class="text-xs text-[#52525B] leading-relaxed">{{ $t('vm.0161') }}</p>
              <div class="flex items-center justify-center gap-2">
                <button type="button" class="min-h-[40px] px-4 rounded-md bg-[#18181B] hover:bg-[#2A2A2E] text-white text-xs font-medium disabled:opacity-60" :disabled="waking" @click="wakeVm">{{ waking ? $t('vm.0162') : $t('vm.0163') }}</button>
                <button type="button" class="min-h-[40px] px-3 rounded-md border border-[#EAEAEF] text-[#111113] text-xs font-medium hover:border-[#18181B]" @click="connectVm()">{{ $t('vm.0164') }}</button>
              </div>
            </div>
            <div v-else-if="errorMsg" class="max-w-md bg-white rounded-xl p-5 text-center space-y-3 shadow-lg">
              <div class="w-11 h-11 mx-auto rounded-full flex items-center justify-center" :class="errorKind === 'auth' ? 'bg-[#FEF2F2] text-[#B42318]' : 'bg-[#F4F4F6] text-[#52525B]'">
                <KeyRound v-if="errorKind === 'auth'" class="w-5 h-5" />
                <WifiOff v-else class="w-5 h-5" />
              </div>
              <p class="text-sm font-semibold text-[#111113]">{{ errorKind === 'auth' ? $t('vm.0165') : $t('vm.0166') }}</p>
              <p class="text-xs text-[#52525B] leading-relaxed">{{ errorMsg }}</p>
              <div class="flex flex-wrap justify-center gap-2">
                <button v-if="errorKind === 'auth'" type="button" class="min-h-[40px] px-3.5 rounded-md bg-[#18181B] hover:bg-[#2A2A2E] text-white text-xs font-medium" @click="emit('relogin')">{{ $t('vm.0167') }}</button>
                <button type="button" class="min-h-[40px] px-3.5 rounded-md text-xs font-medium" :class="errorKind === 'auth' ? 'border border-[#EAEAEF] text-[#111113]' : 'bg-[#18181B] text-white'" @click="connectVm()">{{ $t('vm.0168') }}</button>
                <button type="button" class="min-h-[40px] px-3.5 rounded-md border border-[#EAEAEF] text-[#52525B] text-xs" @click="emit('close')">{{ $t('vm.0037') }}</button>
              </div>
            </div>
            <div v-else-if="loading || !session?.vnc_url" class="text-white/85 text-xs flex items-center gap-2">
              <RefreshCw class="w-4 h-4 animate-spin text-[#D4D4D8]" />{{ $t('vm.0169') }}{{ agent.handle }}{{ $t('vm.0170') }}</div>
            <iframe v-else ref="iframeEl" :key="iframeKey" :src="session.vnc_url" class="w-full h-full border-0 bg-[#111113]" allow="clipboard-read; clipboard-write" />
          </div>
          <VmMobileToolbar
            v-if="session?.active"
            :agent-id="agent.id"
            :iframe-el="iframeEl"
            :task-id="session?.task_id"
            @refresh="connectVm(session?.task_id || undefined)"
            @toggle-chat="onToolbarToggleChat"
            @toast="emit('toast', $event)"
          />
        </div>

        <button
          v-if="mobilePane === 'chat'"
          type="button"
          :aria-label="$t('vm.0236')"
          class="lg:hidden absolute inset-0 z-20 bg-black/30"
          @click="mobilePane = 'screen'"
        />
        <!-- 右侧：本服 1v1 实时对话栏（窄屏为抽屉层，不挤压远控画布） -->
        <div
          class="min-h-0 h-full"
          :class="[
            mobilePane === 'chat' ? 'flex w-full lg:w-auto max-lg:absolute max-lg:inset-y-0 max-lg:right-0 max-lg:z-30 max-lg:w-[min(360px,88vw)] max-lg:shadow-2xl vm-drawer' : 'hidden',
            showChatDesktop ? 'lg:flex' : 'lg:hidden',
          ]"
        >
          <VmSideChatPane
            :agent="agent"
            :is-user-control="isUserControl"
            :owner-name="ownerName"
            @release-before-send="onRelease(false)"
            @preview-image="previewUrl = $event"
            @toast="emit('toast', $event)"
          />
        </div>
      </div>

      <div v-if="previewUrl" class="fixed inset-0 bg-black/80 backdrop-blur-sm z-[60] flex items-center justify-center p-6 animate-fade" @click="previewUrl = null">
        <img :src="previewUrl" class="max-w-[92vw] max-h-[90vh] rounded-xl shadow-2xl object-contain outline outline-1 -outline-offset-1 outline-white/10" @click.stop />
      </div>
    </div>
  </div>
</template>

<style scoped>
.vm-drawer { animation: vm-drawer-in 0.18s ease-out; }
@keyframes vm-drawer-in {
  from { transform: translateX(16px); opacity: 0; }
  to { transform: translateX(0); opacity: 1; }
}
</style>
