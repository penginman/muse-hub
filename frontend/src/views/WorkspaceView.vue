<script setup lang="ts">import { t as i18nText } from '@/i18n'

import { computed, nextTick, onMounted, onUnmounted, ref } from 'vue'
import { confirmDialog } from '@/composables/useConfirm'
import { useAuthStore } from '@/stores/auth'
import { useWsStore } from '@/stores/ws'
import { useWorkspaceStore } from '@/stores/workspace'
import { useWorkspaceActions } from '@/composables/useWorkspaceActions'
import { useNativeRealtimeRefresh } from '@/composables/useNativeRealtimeRefresh'
import { defineResilientModal, useLazyMount } from '@/composables/useLazyMount'
import { ApiError } from '@/api/client'
import { agentApi } from '@/api/agents'
import AppNavRail from '@/components/layout/AppNavRail.vue'
import type { NavSection, RightDrawerTab } from '@/types/navigation'
import MobileBottomNav from '@/components/layout/MobileBottomNav.vue'
import MobileMoreSheet from '@/components/layout/MobileMoreSheet.vue'
import SessionListPane from '@/components/layout/SessionListPane.vue'
import ChatStage from '@/components/chat/ChatStage.vue'
import RightDrawer from '@/components/layout/RightDrawer.vue'
import OverviewView from '@/components/overview/OverviewView.vue'
import AgentDirectoryView from '@/components/agents/AgentDirectoryView.vue'
import RoleGalleryView from '@/components/roles/RoleGalleryView.vue'
import ApprovalCenterView from '@/components/tasks/ApprovalCenterView.vue'
import ToastStack from '@/components/shared/ToastStack.vue'
import { useMobileLayer, useOverlayLayer } from '@/components/layout/overlayLayer'
import type { AgentOut, MessageOut } from '@/types/muse'

// 低频弹窗按需加载：首屏不进入主包，打开时再拉取对应 chunk；瞬时 502 自动重试。
const CommandPalette = defineResilientModal(() => import('@/components/layout/CommandPalette.vue'))
const AddAgentModal = defineResilientModal(() => import('@/components/agents/AddAgentModal.vue'))
const CloudLoginModal = defineResilientModal(() => import('@/components/vm/CloudLoginModal.vue'))
const VmScreenModal = defineResilientModal(() => import('@/components/vm/VmScreenModal.vue'))
const WorkspaceFilesModal = defineResilientModal(() => import('@/components/vm/WorkspaceFilesModal.vue'))
const SettingsModal = defineResilientModal(() => import('@/components/settings/SettingsModal.vue'))
const CreateChannelModal = defineResilientModal(() => import('@/components/channels/CreateChannelModal.vue'))
const CreateTaskModal = defineResilientModal(() => import('@/components/tasks/CreateTaskModal.vue'))
const SecretDispatchModal = defineResilientModal(() => import('@/components/channels/SecretDispatchModal.vue'))

const auth = useAuthStore()
const ws = useWsStore()
const store = useWorkspaceStore()
const actions = useWorkspaceActions()

const activeNav = ref<NavSection>('chat')
const drawerOpen = ref(typeof window !== 'undefined' ? window.innerWidth >= 1024 : true)
const mobileChatDetailOpen = ref(false)
const mobileMoreOpen = ref(false)
const paletteOpen = ref(false)
const rightTab = ref<RightDrawerTab>('tasks')
const chatStageRef = ref<InstanceType<typeof ChatStage> | null>(null)
const isMobileLayer = useMobileLayer()
// 手机端「列表 → 详情」也是一层：系统返回/Escape 只退回列表，不退出页面。
useOverlayLayer({
  isOpen: () => mobileChatDetailOpen.value && activeNav.value === 'chat',
  enabled: isMobileLayer,
  root: () => (chatStageRef.value?.$el as HTMLElement | undefined) ?? null,
  dismiss: () => {
    mobileChatDetailOpen.value = false
  },
})
const overviewRef = ref<InstanceType<typeof OverviewView> | null>(null)
const directoryRef = ref<InstanceType<typeof AgentDirectoryView> | null>(null)
const addAgentOpen = ref(false)
const editingAgent = ref<AgentOut | null>(null)
const cloudLoginAgent = ref<AgentOut | null>(null)
const cloudLoginMode = ref<'login' | 'browse'>('login')
const cloudLoginStartUrl = ref<string | undefined>(undefined)
const vmScreenAgent = ref<AgentOut | null>(null)
const workspaceFilesAgent = ref<AgentOut | null>(null)
const settingsOpen = ref(false)
const channelModalOpen = ref(false)
const channelModalMode = ref<'create' | 'members'>('create')
const taskModalOpen = ref(false)
const taskDraft = ref<{ title: string; instruction: string; assigneeId: number | null } | null>(null)
const secretModalOpen = ref(false)
const addAgentMounted = useLazyMount(() => addAgentOpen.value || editingAgent.value)
const secretModalMounted = useLazyMount(() => secretModalOpen.value)
const cloudLoginMounted = useLazyMount(() => cloudLoginAgent.value)
const vmScreenMounted = useLazyMount(() => vmScreenAgent.value)
const workspaceFilesMounted = useLazyMount(() => workspaceFilesAgent.value)
const settingsMounted = useLazyMount(() => settingsOpen.value)
const channelModalMounted = useLazyMount(() => channelModalOpen.value)
const taskModalMounted = useLazyMount(() => taskModalOpen.value)
const paletteMounted = useLazyMount(() => paletteOpen.value)

function onGlobalShortcut(event: KeyboardEvent) {
  if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
    event.preventDefault()
    paletteOpen.value = !paletteOpen.value
  }
}
onMounted(() => window.addEventListener('keydown', onGlobalShortcut))
onUnmounted(() => window.removeEventListener('keydown', onGlobalShortcut))
const directAgents = computed(() => store.agents.filter((a) => a.transport === 'muse_direct'))
const realtimeAgentId = computed(() => store.latestHandshakedAgentId)

useNativeRealtimeRefresh(realtimeAgentId, () => {
  void store.refreshAll()
  void store.loadMuseNativeTasks()
})

function openCloudBrowser(agent: AgentOut, mode: 'login' | 'browse', startUrl?: string) {
  vmScreenAgent.value = null
  cloudLoginMode.value = mode
  cloudLoginStartUrl.value = startUrl
  cloudLoginAgent.value = agent
}
function openCredentialCardInCloud(payload: { agentId: number; url: string }) {
  const agent = store.agents.find((item) => item.id === payload.agentId)
  if (agent) {
    openCloudBrowser(agent, 'browse', payload.url)
    return
  }
  store.pushToast(i18nText('settings.0087'), 'error')
}
function openActiveChannelVm(agentId?: number) {
  const target = agentId ? directAgents.value.find((a) => a.id === agentId) : null
  if (target) { vmScreenAgent.value = target; return }
  const ch = store.activeChannel
  if (ch?.dm_agent_id) {
    const dm = directAgents.value.find((a) => a.id === ch.dm_agent_id)
    if (dm) { vmScreenAgent.value = dm; return }
  }
  const memberIds = new Set(ch?.members.map((m) => m.agent_id) || [])
  vmScreenAgent.value = directAgents.value.find((a) => memberIds.has(a.id)) || directAgents.value[0] || null
}
onMounted(async () => {
  if (auth.token) {
    store.bindRealtime(auth.token)
    try { await store.refreshAll() }
    catch (err) { store.pushToast(err instanceof ApiError ? err.message : i18nText("layout.0065"), 'error') }
  }
})
onUnmounted(() => store.teardownRealtime())

function openCreateAgent() { editingAgent.value = null; addAgentOpen.value = true }
function openTaskFromMessage(msg: MessageOut) {
  const firstLine = msg.content.trim().split('\n')[0].trim().slice(0, 40)
  taskDraft.value = {
    title: firstLine || i18nText("layout.0066", { 0: msg.id }),
    instruction: msg.content,
    assigneeId: msg.sender_type === 'agent' ? msg.sender_id : null,
  }
  taskModalOpen.value = true
}
function closeTaskModal() { taskModalOpen.value = false; taskDraft.value = null }
function onTaskCreated(msg: string) {
  store.pushToast(msg, 'success')
  taskDraft.value = null
  if (store.activeChannelId) void store.loadActiveChannelData(store.activeChannelId)
}
function openEditCredentials(agent: AgentOut) { editingAgent.value = agent; addAgentOpen.value = true }
function selectNav(section: NavSection) { activeNav.value = section; mobileChatDetailOpen.value = false }
async function selectChannelFromList(channelId: number) { mobileChatDetailOpen.value = true; await store.selectChannel(channelId) }
async function openDmAndSwitch(agentId: number) { activeNav.value = 'chat'; mobileChatDetailOpen.value = true; await store.openDmWithAgent(agentId) }
async function jumpChannelAndSwitch(channelId: number) { activeNav.value = 'chat'; mobileChatDetailOpen.value = true; await store.selectChannel(channelId) }
async function openChannelTask(channelId: number) {
  activeNav.value = 'chat'
  rightTab.value = 'tasks'
  drawerOpen.value = true
  mobileChatDetailOpen.value = true
  await store.selectChannel(channelId)
}
async function onPaletteAction(action: string) {
  if (action === 'new-group') { channelModalMode.value = 'create'; channelModalOpen.value = true }
  else if (action === 'add-agent') openCreateAgent()
  else if (action === 'dispatch-task') {
    if (!store.activeChannel) {
      const first = store.channels[0]
      if (!first) { store.pushToast(i18nText("layout.0067"), 'info'); return }
      await store.selectChannel(first.id)
    }
    taskDraft.value = null
    taskModalOpen.value = true
  }
  else if (action === 'settings') settingsOpen.value = true
  else if (action === 'fleet-check') {
    try {
      const res = await agentApi.healthCheck(true)
      const bad = res.results.filter((r) => !r.ok).length
      store.pushToast(bad ? i18nText("tasks.0030", { 0: res.checked, "1": bad }) : i18nText("tasks.0031", { 0: res.checked }), bad ? 'error' : 'success')
      await store.refreshAll()
    } catch (err) { store.pushToast(err instanceof ApiError ? err.message : i18nText("layout.0068"), 'error') }
  } else if (action === 'quota-center') {
    activeNav.value = 'overview'
    await nextTick()
    overviewRef.value?.openQuotaCenter()
  } else if (action === 'invite') {
    activeNav.value = 'agents'
    await nextTick()
    directoryRef.value?.openTool('invite')
  } else if (action === 'overview' || action === 'approvals' || action === 'roles') selectNav(action)
}
async function onChannelModalUpdated(msg: string, selectId?: number) {
  store.pushToast(msg, 'success')
  await store.refreshAll()
  if (selectId) { await store.selectChannel(selectId); activeNav.value = 'chat'; mobileChatDetailOpen.value = true }
}
function onLogoutConfirmed() { store.teardownRealtime(); auth.logout() }
async function onLogout() { if (await confirmDialog(i18nText("layout.0027"))) onLogoutConfirmed() }
</script>

<template>
  <div class="h-[100dvh] overflow-hidden flex flex-col md:flex-row bg-white text-[14px]">
    <AppNavRail :username="auth.user?.username || 'admin'" :active-nav="activeNav" :total-unread="store.totalUnread" :pending-count="store.pendingInteractions.length" :agent-count="store.agents.length" :is-muted="Boolean(store.activeChannel?.is_muted)" :ws-connected="ws.connected" :active-right-tab="rightTab" :drawer-open="drawerOpen" @select-nav="selectNav" @open-palette="paletteOpen = true" @open-context="drawerOpen = true; rightTab = 'workspace'" @toggle-mute="actions.onToggleMute" @open-settings="settingsOpen = true" @logout="onLogout" />

    <div class="flex-1 min-h-0 min-w-0 flex overflow-hidden relative">
      <template v-if="activeNav === 'chat'">
        <div class="min-h-0 w-full md:w-auto" :class="mobileChatDetailOpen ? 'hidden md:flex' : 'flex'">
          <SessionListPane :channels="store.channels" :agents="store.agents" :active-channel-id="store.activeChannelId" :unread-by-channel="store.unreadByChannel" :last-preview-by-channel="store.lastPreviewByChannel" :online-count="store.onlineAgentCount" :loading="store.initialLoading" @select-channel="selectChannelFromList" @open-dm="openDmAndSwitch" @open-palette="paletteOpen = true" @open-create-channel="channelModalMode = 'create'; channelModalOpen = true" @open-add-agent="openCreateAgent" @edit-credentials="openEditCredentials" />
        </div>
        <ChatStage ref="chatStageRef" :class="mobileChatDetailOpen ? '' : 'max-md:hidden'" :channel="store.activeChannel" :messages="store.messages" :agents="store.agents" :tasks="store.tasks" :interactions="store.interactions" :owner-name="auth.user?.username || 'Owner'" :has-more-messages="store.hasMoreMessages" :loading-older="store.loadingOlderMessages" :loading-messages="store.loadingMessages" @send="actions.onSendMessage" @load-older="store.loadOlderMessages()" @toggle-mute="actions.onToggleMute" @toggle-drawer="drawerOpen = !drawerOpen" @open-activity="drawerOpen = true; rightTab = 'native'" @toggle-mobile-nav="mobileChatDetailOpen = false" @back-to-list="mobileChatDetailOpen = false" @open-add-member="channelModalMode = 'members'; channelModalOpen = true" @open-add-agent="openCreateAgent" @go-roles="activeNav = 'roles'" @open-vm-screen="openActiveChannelVm" @create-task-from-message="openTaskFromMessage" @open-create-task="taskDraft = null; taskModalOpen = true" @open-secret="secretModalOpen = true" @stop-generating="actions.onStopGenerating" @clear-channel="actions.onClearChannel" @delete-channel="actions.onDeleteChannel" @choose-option="actions.onChooseOption" @pin-message="actions.onPinMessage" @delete-message="actions.onDeleteMessage" @retry-message="actions.onRetryMessage" @toast="store.pushToast($event.text, $event.tone)" @respond-interaction="actions.onRespondInteraction" @open-cloud="openCredentialCardInCloud" />
        <div v-if="drawerOpen" class="fixed inset-0 bg-black/30 backdrop-blur-[1px] z-30 lg:hidden animate-fade" @click="drawerOpen = false" />
        <RightDrawer :open="drawerOpen" :loading="store.initialLoading" :active-tab="rightTab" :channel-id="store.activeChannelId" :ticket-refresh-key="store.ticketRefreshSeq" :tasks="store.tasks" :muse-native-tasks="store.museNativeTasks" :muse-native-loading="store.museNativeLoading" :agents="store.agents" :channels="store.channels" :messages="store.messages" :context-bundle="store.contextBundle" @close="drawerOpen = false" @change-tab="rightTab = $event" @create-task="taskDraft = null; taskModalOpen = true" @pin-context="actions.onPinContext" @delete-context="actions.onDeleteContext" @refresh-context="store.activeChannelId && store.loadActiveChannelData(store.activeChannelId)" @toast="store.pushToast($event.text, $event.tone)" @cancel-task="actions.onCancelTask" @reassign-task="actions.onReassignTask" @task-changed="store.activeChannelId && store.loadActiveChannelData(store.activeChannelId)" @refresh-muse-tasks="store.loadMuseNativeTasks()" @control-muse-task="actions.onControlMuseTask" @clear-expired-muse-tasks="actions.onClearExpiredMuseTasks" @preview-image="chatStageRef?.openLightbox($event)" @jump-message="chatStageRef?.jumpToMessage($event); if (drawerOpen) drawerOpen = false" @open-vm-screen="openActiveChannelVm" @stop-generating="actions.onStopGenerating" />
      </template>

      <OverviewView v-else-if="activeNav === 'overview'" ref="overviewRef" :agents="store.agents" :channels="store.channels" @toast="store.pushToast($event.text, $event.tone)" @open-chat="jumpChannelAndSwitch" @open-dm="openDmAndSwitch" @open-vm="vmScreenAgent = $event" @open-cloud-login="openCloudBrowser($event, 'login')" @open-channel-task="openChannelTask" @open-approvals="selectNav('approvals')" @open-add-agent="openCreateAgent" @refreshed="store.refreshAll()" />

      <AgentDirectoryView v-else-if="activeNav === 'agents'" ref="directoryRef" :agents="store.agents" :online-count="store.onlineAgentCount" @add-agent="openCreateAgent" @open-dm="openDmAndSwitch" @edit-agent="openEditCredentials" @cloud-login="openCloudBrowser($event, 'login')" @browse-agent="openCloudBrowser($event, 'browse')" @open-vm-screen="vmScreenAgent = $event" @open-workspace-files="workspaceFilesAgent = $event" @open-settings="settingsOpen = true" @go-roles="activeNav = 'roles'" @toast="store.pushToast($event.text, $event.tone)" @refreshed="store.refreshAll()" />

      <RoleGalleryView v-else-if="activeNav === 'roles'" :agents="store.agents" :channels="store.channels" @applied="store.pushToast($event, 'success'); store.refreshAll()" @open-channel="jumpChannelAndSwitch" @toast="store.pushToast($event.text, $event.tone)" />

      <ApprovalCenterView v-else-if="activeNav === 'approvals'" :interactions="store.interactions" :channels="store.channels" :agents="store.agents" @respond="actions.onRespondInteraction" @jump-channel="jumpChannelAndSwitch" @open-vm="vmScreenAgent = $event" @open-cloud="openCredentialCardInCloud" @refresh="store.refreshAll()" @toast="store.pushToast($event.text, $event.tone)" />
    </div>

    <MobileBottomNav :class="activeNav === 'chat' && mobileChatDetailOpen ? 'max-md:hidden' : ''" :active-nav="activeNav" :total-unread="store.totalUnread" :pending-count="store.pendingInteractions.length" :agent-count="store.agents.length" :ws-connected="ws.connected" @select-nav="selectNav" @open-more="mobileMoreOpen = true" @logout="onLogout" />
    <MobileMoreSheet :open="mobileMoreOpen" :agents="store.agents" @close="mobileMoreOpen = false" @select-nav="selectNav" @open-settings="settingsOpen = true" @logout="onLogoutConfirmed" @toast="store.pushToast($event.text, $event.tone)" />

    <AddAgentModal v-if="addAgentMounted" :open="addAgentOpen" :editing-agent="editingAgent" :latest-handshaked-agent-id="store.latestHandshakedAgentId" :active-channel-id="store.activeChannelId" :channels="store.channels" @close="addAgentOpen = false" @saved="store.pushToast($event, 'success'); store.refreshAll()" @open-cloud-login="openCloudBrowser($event, 'login')" />
    <SecretDispatchModal v-if="secretModalMounted" :open="secretModalOpen" :channel="store.activeChannel" :agents="store.agents" @close="secretModalOpen = false" @sent="actions.onSecretSent" />
    <CloudLoginModal v-if="cloudLoginMounted" :agent="cloudLoginAgent" :mode="cloudLoginMode" :start-url="cloudLoginStartUrl" @close="cloudLoginAgent = null; cloudLoginStartUrl = undefined" @captured="store.pushToast($event, 'success'); store.refreshAll()" />
    <VmScreenModal v-if="vmScreenMounted" :agent="vmScreenAgent" :direct-agents="directAgents" :owner-name="auth.user?.username || 'Owner'" @close="vmScreenAgent = null" @switch-agent="vmScreenAgent = $event" @toast="store.pushToast($event.text, $event.tone)" @relogin="vmScreenAgent && openCloudBrowser(vmScreenAgent, 'login')" />
    <WorkspaceFilesModal v-if="workspaceFilesMounted" :agent="workspaceFilesAgent" @close="workspaceFilesAgent = null" @saved="store.pushToast($event, 'success'); store.refreshAll()" @toast="store.pushToast($event.text, $event.tone)" />
    <SettingsModal v-if="settingsMounted" :open="settingsOpen" @close="settingsOpen = false" @toast="store.pushToast($event.text, $event.tone)" />
    <CreateChannelModal v-if="channelModalMounted" :open="channelModalOpen" :mode="channelModalMode" :channel="store.activeChannel" :agents="store.agents" @close="channelModalOpen = false" @updated="onChannelModalUpdated" />
    <CreateTaskModal v-if="taskModalMounted" :open="taskModalOpen" :channel="store.activeChannel" :agents="store.agents" :initial-draft="taskDraft" @close="closeTaskModal" @created="onTaskCreated" />

    <CommandPalette v-if="paletteMounted" :open="paletteOpen" :listen-global="false" :channels="store.channels" :agents="store.agents" @close="paletteOpen = false" @request-toggle="paletteOpen = !paletteOpen" @select-channel="jumpChannelAndSwitch" @open-dm="openDmAndSwitch" @open-vm="vmScreenAgent = $event" @open-soul="workspaceFilesAgent = $event" @action="onPaletteAction" />
    <ToastStack :toasts="store.toasts" />
  </div>
</template>
