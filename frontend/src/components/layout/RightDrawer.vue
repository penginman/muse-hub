<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { ChevronRight, X } from 'lucide-vue-next'
import ChannelFilesPane from '@/components/channels/ChannelFilesPane.vue'
import ChannelMemoryPane from '@/components/channels/ChannelMemoryPane.vue'
import AgentDetailPane from '@/components/channels/AgentDetailPane.vue'
import ChannelMembersPane from '@/components/channels/ChannelMembersPane.vue'
import ChannelThreadsPane from '@/components/channels/ChannelThreadsPane.vue'
import ChannelWorkspacePane from '@/components/channels/ChannelWorkspacePane.vue'
import ChannelSchedulePane from '@/components/tasks/ChannelSchedulePane.vue'
import ExecutionStatusPane from '@/components/tasks/ExecutionStatusPane.vue'
import { scheduledJobApi } from '@/api/scheduled-jobs'
import TaskTicketPanel from '@/components/tasks/TaskTicketPanel.vue'
import type { RightDrawerTab } from '@/types/navigation'
import type { AgentOut, ChannelOut, ContextBundleOut, MessageOut, MuseNativeTaskOut, TaskOut } from '@/types/muse'
import { useMobileLayer, useOverlayLayer } from '@/components/layout/overlayLayer'

const props = defineProps<{
  open: boolean; activeTab: RightDrawerTab; channelId: number | null; tasks: TaskOut[]; museNativeTasks: MuseNativeTaskOut[];
  museNativeLoading: boolean; agents: AgentOut[]; channels: ChannelOut[]; messages: MessageOut[]; contextBundle: ContextBundleOut | null; loading?: boolean; ticketRefreshKey?: number
}>()

const emit = defineEmits<{
  (e: 'close'): void; (e: 'changeTab', tab: RightDrawerTab): void
  (e: 'pinContext', payload: { content: string; kind: 'decision' | 'fact' }): void
  (e: 'deleteContext', itemId: number): void
  (e: 'refreshContext'): void
  (e: 'toast', payload: { text: string; tone: 'info' | 'success' | 'error' }): void
  (e: 'createTask'): void
  (e: 'taskChanged'): void
  (e: 'cancelTask', taskId: number): void; (e: 'reassignTask', payload: { taskId: number; agentId: number }): void
  (e: 'refreshMuseTasks'): void
  (e: 'controlMuseTask', payload: { agentId: number; jobId: string; action: 'pause' | 'resume' | 'run' | 'delete' }): void
  (e: 'clearExpiredMuseTasks', items: Array<{ agentId: number; jobId: string }>): void
  (e: 'previewImage', url: string): void; (e: 'jumpMessage', msgId: number): void
  (e: 'openVmScreen', agentId?: number): void; (e: 'stopGenerating', agentId?: number): void
}>()

const rootRef = ref<HTMLElement | null>(null)
const panelRef = ref<HTMLElement | null>(null)
const isMobile = useMobileLayer()

useOverlayLayer({
  isOpen: () => props.open,
  enabled: isMobile,
  root: () => rootRef.value,
  dismiss: () => emit('close'),
})

watch(
  () => props.open,
  (open) => {
    if (open && isMobile()) nextTick(() => panelRef.value?.focus({ preventScroll: true }))
  },
)

const activeChannel = computed(() => props.channels.find((c) => c.id === props.channelId) || null)
const mediaCount = computed(() => props.messages.reduce((n, m) => n + (m.meta?.attachments?.length || 0), 0))
const memoryCount = computed(() => (props.contextBundle?.tier1 || []).filter((i) => i.kind !== 'thread_summary').length)
const activeTaskCount = computed(() => props.tasks.filter((t) => ['pending', 'running', 'waiting_human', 'rejected'].includes(t.status)).length)
const channelMembers = computed(() => {
  const ids = new Set(activeChannel.value?.members.map((member) => member.agent_id) ?? [])
  return props.agents.filter((agent) => ids.has(agent.id))
})
const selectedAgentId = ref<number | null>(null)
const selectedAgent = computed(() => channelMembers.value.find((agent) => agent.id === selectedAgentId.value) || null)
const selectedChannelRole = computed(() =>
  activeChannel.value?.members.find((member) => member.agent_id === selectedAgentId.value)?.channel_role,
)
function openAgentDetail(agentId: number) {
  selectedAgentId.value = agentId
  if (props.activeTab !== 'members') emit('changeTab', 'members')
}
watch(() => props.channelId, () => { selectedAgentId.value = null })
// The schedules badge counts this channel's in-app scheduled jobs only;
// native schedules no longer appear in the channel rail.
const scheduleCount = ref(0)
let scheduleSeq = 0
watch(
  () => props.channelId,
  async (channelId) => {
    const seq = ++scheduleSeq
    scheduleCount.value = 0
    if (!channelId) return
    try {
      const res = await scheduledJobApi.list(channelId)
      if (seq !== scheduleSeq || props.channelId !== channelId) return
      scheduleCount.value = (res.items || []).filter((job) => job.enabled).length
    } catch {
      if (seq === scheduleSeq) scheduleCount.value = 0
    }
  },
  { immediate: true },
)
</script>

<template>
  <aside
    v-if="open"
    ref="rootRef"
    role="dialog"
    aria-modal="true"
    :aria-label="$t('common.3803')"
    tabindex="-1"
    class="fixed inset-x-0 bottom-0 top-[8dvh] rounded-t-2xl sm:inset-y-0 sm:left-auto sm:top-0 sm:right-0 sm:rounded-none z-40 w-full sm:w-[88vw] sm:max-w-[360px] shadow-2xl lg:static lg:z-auto lg:w-[316px] lg:shadow-none shrink-0 border-t sm:border-t-0 sm:border-l border-[#E8E8EC] bg-[#F7F7F8] flex flex-col safe-bottom overflow-hidden animate-sheet sm:animate-drawer focus:outline-none"
  >
    <div class="sm:hidden flex justify-center pt-2 pb-0.5 shrink-0"><span class="w-9 h-1 rounded-full bg-[#D4D4D8]" /></div>
    <div class="h-[52px] sm:h-[56px] px-3 sm:px-4 border-b border-[#ECECEF] flex items-center justify-between shrink-0 gap-2">
      <div class="flex flex-1 items-center text-[12px] text-[#6E6E77] h-full">
        <button class="relative flex h-full flex-1 items-center justify-center gap-1" :class="activeTab === 'tasks' ? 'tab-active' : 'hover:text-[#111113]'" @click="emit('changeTab', 'tasks')">{{ $t('layout.0109') }}<span v-if="activeTaskCount > 0" class="rounded-full bg-[#E4E4E8] px-1 text-[10px] leading-4 text-[#52525B]">{{ activeTaskCount }}</span></button>
        <button class="relative flex h-full flex-1 items-center justify-center" :class="activeTab === 'members' ? 'tab-active' : 'hover:text-[#111113]'" @click="emit('changeTab', 'members')">{{ $t('layout.0110') }}</button>
        <button class="relative flex h-full flex-1 items-center justify-center" :class="activeTab === 'native' ? 'tab-active' : 'hover:text-[#111113]'" @click="emit('changeTab', 'native')">{{ $t('layout.0039') }}</button>
        <button class="relative flex h-full flex-1 items-center justify-center gap-1" :class="activeTab === 'schedules' ? 'tab-active' : 'hover:text-[#111113]'" @click="emit('changeTab', 'schedules')">{{ $t('layout.0040') }}<span v-if="scheduleCount > 0" class="rounded-full bg-[#E4E4E8] px-1 text-[10px] leading-4 text-[#52525B]">{{ scheduleCount }}</span></button>
        <button class="relative flex h-full flex-1 items-center justify-center" :class="activeTab === 'workspace' ? 'tab-active' : 'hover:text-[#111113]'" @click="emit('changeTab', 'workspace')">{{ $t('layout.0076') }}</button>
      </div>
      <button type="button" :title="$t('common.3889')" class="w-9 h-9 sm:w-7 sm:h-7 -mr-1 sm:mr-0 rounded-lg pressable text-[#8A8A93] hover:text-[#111113] hover:bg-black/[0.05] shrink-0 flex items-center justify-center" @click="emit('close')" :aria-label="$t('common.3889')"><X class="w-4 h-4" /></button>
    </div>

    <ChannelThreadsPane
      v-if="activeTab === 'threads'"
      :channel-id="channelId"
      @toast="emit('toast', $event)"
    />
    <AgentDetailPane
      v-else-if="activeTab === 'members' && selectedAgent"
      :agent="selectedAgent"
      :agents="agents"
      :channel-id="channelId"
      :channel-role="selectedChannelRole"
      :muse-native-tasks="museNativeTasks"
      :muse-native-loading="museNativeLoading"
      @back="selectedAgentId = null"
      @toast="emit('toast', $event)"
      @refresh-muse-tasks="emit('refreshMuseTasks')"
      @control-muse-task="emit('controlMuseTask', $event)"
      @clear-expired-muse-tasks="emit('clearExpiredMuseTasks', $event)"
    />
    <ChannelMembersPane
      v-else-if="activeTab === 'members'"
      :channel="activeChannel"
      @toast="emit('toast', $event)"
      @changed="emit('refreshContext')"
      @open-agent="openAgentDetail"
    />
    <!-- Task tickets replace the legacy heavy task board (cross-channel queue,
         scheduler panels, heavy create form). TaskBoardPanel code is retained
         but no longer rendered. -->
    <TaskTicketPanel
      v-else-if="activeTab === 'tasks'"
      :channel-id="channelId"
      :agents="agents"
      :legacy-tasks="tasks"
      :refresh-key="ticketRefreshKey"
      @toast="emit('toast', $event)"
      @jump-message="emit('jumpMessage', $event)"
    />
    <div v-else-if="activeTab === 'native'" class="flex-1 overflow-y-auto feishu-scroll p-3 space-y-4 text-xs">
      <ExecutionStatusPane
        :channel-id="channelId"
        :agents="channelMembers"
        :messages="messages"
        @open-vm-screen="emit('openVmScreen', $event)"
        @stop-generating="emit('stopGenerating', $event)"
      />
      <div class="rounded-xl border border-[#EAEAEF] bg-white p-3">
        <p class="font-semibold text-[#111113]">{{ $t('layout.0115') }}</p>
        <p class="mt-0.5 text-[11px] leading-relaxed text-[#8A8A93]">{{ $t('layout.0116') }}</p>
        <div class="mt-2 flex flex-wrap gap-1.5">
          <button
            v-for="member in channelMembers"
            :key="member.id"
            type="button"
            class="min-h-10 sm:min-h-0 inline-flex items-center gap-0.5 rounded-full border border-[#EAEAEF] bg-white px-2 py-1 text-[11px] font-medium text-[#52525B] hover:bg-[#F4F4F5] hover:text-[#111113]"
            @click="openAgentDetail(member.id)"
          >
            {{ member.display_name }}<ChevronRight class="h-3 w-3 text-[#A1A1AA]" />
          </button>
        </div>
      </div>
    </div>
    <ChannelSchedulePane
      v-else-if="activeTab === 'schedules'"
      :channel-id="channelId"
      :agents="agents"
      :channels="channels"
      @toast="emit('toast', $event)"
      @count-change="scheduleCount = $event"
    />
    <ChannelFilesPane v-else-if="activeTab === 'files'" :messages="messages" :loading="loading" @preview-image="emit('previewImage', $event)" @jump-message="emit('jumpMessage', $event)" />
    <ChannelWorkspacePane v-else-if="activeTab === 'workspace'" :channel-id="channelId" :messages="messages" @preview-image="emit('previewImage', $event)" @jump-message="emit('jumpMessage', $event)" />
    <ChannelMemoryPane v-else :channel-id="channelId" :context-bundle="contextBundle" :agents="agents" @pin-context="emit('pinContext', $event)" @delete-context="emit('deleteContext', $event)" @refresh-context="emit('refreshContext')" @toast="emit('toast', $event)" />
  </aside>
</template>
