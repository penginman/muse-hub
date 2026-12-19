import { t as i18nText } from '@/i18n'
import { channelApi } from '@/api/channels'
import { confirmDialog } from '@/composables/useConfirm'
import { interactionApi } from '@/api/interactions'
import { messageApi } from '@/api/messages'
import { taskApi } from '@/api/tasks'
import { ApiError } from '@/api/client'
import { useWorkspaceStore } from '@/stores/workspace'
import { useOutboxStore, isDefinitiveRejection } from '@/stores/outbox'
import { useAuthStore } from '@/stores/auth'
import type { MessageOut } from '@/types/muse'

export function useWorkspaceActions() {
  const store = useWorkspaceStore()

  async function onSendMessage(payload: { content: string; mode: 'chat' | 'discuss'; attachmentIds: string[]; onFail?: () => void; onQueued?: () => void }) {
    if (!store.activeChannelId) return
    const channelId = store.activeChannelId
    const outbox = useOutboxStore()
    const queue = (attempted: boolean) => {
      outbox.enqueue({
        channelId,
        content: payload.content,
        mode: payload.mode,
        attachmentIds: payload.attachmentIds,
        baselineMessageId: store.lastKnownMessageId(channelId),
        attempted,
        owner: useAuthStore().user?.username,
      })
      payload.onQueued?.()
      store.pushToast(i18nText('chat.0263'), 'info')
    }
    // Offline, or earlier messages for this channel are still queued:
    // join the FIFO instead of overtaking them.
    if ((typeof navigator !== 'undefined' && navigator.onLine === false)
      || outbox.pendingForChannel(channelId) > 0) {
      queue(false)
      void store.flushOutbox()
      return
    }
    try {
      const sent = await channelApi.postMessage(channelId, payload.content, payload.mode, payload.attachmentIds)
      store.upsertMessage(channelId, sent)
    } catch (err) {
      if (isDefinitiveRejection(err)) {
        payload.onFail?.()
        store.pushToast(err instanceof ApiError ? err.message : i18nText("common.0039"), 'error')
        return
      }
      // Network/5xx: the message may or may not have landed. Queue it as
      // attempted so the flush reconciles before resending (no dupes).
      queue(true)
      void store.flushOutbox()
    }
  }

  async function onStopGenerating(agentId?: number) {
    if (!store.activeChannelId) return
    try {
      await channelApi.stopGenerating(store.activeChannelId, agentId)
      store.pushToast(agentId ? i18nText("common.0040") : i18nText("common.0041"), 'info')
      await store.refreshAll()
    } catch (err) {
      store.pushToast(err instanceof ApiError ? err.message : i18nText("common.0042"), 'error')
    }
  }

  async function onClearChannel() {
    // Capture the target before the confirm dialog: switching channels while
    // it is open must not clear the newly active channel instead.
    const channel = store.activeChannel
    if (!channel || !await confirmDialog(i18nText("common.0043", { "0": channel.name }))) return
    try {
      await channelApi.clearMessages(channel.id, true)
      store.clearChannelMessages(channel.id)
      store.pushToast(i18nText("common.0044"), 'success')
    } catch (err) {
      store.pushToast(err instanceof ApiError ? err.message : i18nText("common.0045"), 'error')
    }
  }

  async function onDeleteChannel() {
    const channel = store.activeChannel
    if (!channel || !await confirmDialog(i18nText("common.0046", { "0": channel.name }))) return
    const channelId = channel.id
    try {
      await channelApi.remove(channelId)
      store.dropChannelCache(channelId)
      if (store.activeChannelId === channelId) store.activeChannelId = null
      await store.refreshAll()
      store.pushToast(i18nText("common.0047"), 'success')
    } catch (err) {
      store.pushToast(err instanceof ApiError ? err.message : i18nText("common.0048"), 'error')
    }
  }

  async function onToggleMute() {
    if (!store.activeChannel) return
    try {
      const res = await channelApi.setMute(store.activeChannel.id, !store.activeChannel.is_muted)
      store.activeChannel.is_muted = res.is_muted
      store.pushToast(res.is_muted ? i18nText("common.0049", { "0": res.cancelled_runs }) : i18nText("common.0050"), 'info')
    } catch (err) {
      store.pushToast(err instanceof ApiError ? err.message : i18nText("common.0051"), 'error')
    }
  }

  async function onChooseOption(payload: { messageId: number; option: string; widgetId?: string | null }) {
    try {
      const updated = await messageApi.choose(payload.messageId, payload.option, payload.widgetId)
      if (store.activeChannelId) store.upsertMessage(store.activeChannelId, updated)
      store.pushToast(i18nText("common.0052", { "0": payload.option }), 'success')
    } catch (err) {
      store.pushToast(err instanceof ApiError ? err.message : i18nText("common.0053"), 'error')
    }
  }

  async function onDeleteMessage(messageId: number) {
    try {
      await messageApi.remove(messageId)
      if (store.activeChannelId) store.removeMessage(store.activeChannelId, messageId)
    } catch (err) {
      store.pushToast(err instanceof ApiError ? err.message : i18nText("common.0054"), 'error')
    }
  }

  async function onRetryMessage(payload: { messageId: number; agentId?: number }) {
    if (!store.activeChannelId) return
    try {
      await channelApi.retryMessage(store.activeChannelId, payload.messageId, payload.agentId)
      store.pushToast(i18nText("common.0055"), 'info')
    } catch (err) {
      store.pushToast(err instanceof ApiError ? err.message : i18nText("common.0056"), 'error')
    }
  }

  function onSecretSent(msg: MessageOut) {
    if (store.activeChannelId) store.upsertMessage(store.activeChannelId, msg)
    store.pushToast(i18nText("common.0057"), 'success')
  }

  async function onRespondInteraction(payload: { id: number; action: 'approve' | 'reject' | 'continue' | 'decide'; choice_id?: string; note?: string; pin?: string }) {
    try {
      await interactionApi.respond(payload.id, payload)
      store.pushToast(i18nText("tasks.0077"), 'success')
      if (store.activeChannelId) await store.loadActiveChannelData(store.activeChannelId)
    } catch (err) {
      store.pushToast(err instanceof ApiError ? err.message : i18nText("common.0058"), 'error')
    }
  }

  async function onPinContext(payload: { content: string; kind: 'decision' | 'fact' }) {
    if (!store.activeChannelId) return
    try {
      await channelApi.pinContext(store.activeChannelId, payload.content, payload.kind)
      store.contextBundle = await channelApi.getContext(store.activeChannelId)
      store.pushToast(i18nText("common.0059"), 'success')
    } catch (err) {
      store.pushToast(err instanceof ApiError ? err.message : i18nText("common.0060"), 'error')
    }
  }

  async function onPinMessage(msg: MessageOut) {
    const snippet = msg.content.trim().slice(0, 600)
    if (!snippet) return
    await onPinContext({ content: `[${msg.sender_name}] ${snippet}`, kind: 'decision' })
  }

  async function onDeleteContext(itemId: number) {
    if (!store.activeChannelId) return
    try {
      await channelApi.deleteContext(store.activeChannelId, itemId)
      store.contextBundle = await channelApi.getContext(store.activeChannelId)
      store.pushToast(i18nText("common.0061"), 'info')
    } catch (err) {
      store.pushToast(err instanceof ApiError ? err.message : i18nText("common.0062"), 'error')
    }
  }

  async function onClearExpiredMuseTasks(items: Array<{ agentId: number; jobId: string }>) {
    if (!items.length) return
    let ok = 0
    for (const it of items) {
      try {
        await taskApi.controlMuseNative(it.agentId, it.jobId, 'delete')
        ok += 1
      } catch {
        // continue cleaning remaining expired tasks
      }
    }
    store.pushToast(i18nText("common.0063", { "0": ok }), 'success')
    await store.loadMuseNativeTasks()
  }

  async function onCancelTask(taskId: number) {
    try {
      await taskApi.update(taskId, { status: 'cancelled' })
      store.pushToast(i18nText("common.0064", { "0": taskId }))
      if (store.activeChannelId) await store.loadActiveChannelData(store.activeChannelId)
    } catch (err) {
      store.pushToast(err instanceof ApiError ? err.message : i18nText("common.0065"), 'error')
    }
  }

  async function onReassignTask(payload: { taskId: number; agentId: number }) {
    try {
      await taskApi.update(payload.taskId, { assignee_agent_id: payload.agentId })
      store.pushToast(i18nText("common.0066", { "0": payload.taskId }), 'success')
      if (store.activeChannelId) await store.loadActiveChannelData(store.activeChannelId)
    } catch (err) {
      store.pushToast(err instanceof ApiError ? err.message : i18nText("common.0067"), 'error')
    }
  }

  async function onControlMuseTask(payload: { agentId: number; jobId: string; action: 'pause' | 'resume' | 'run' | 'delete' }) {
    try {
      await taskApi.controlMuseNative(payload.agentId, payload.jobId, payload.action)
      store.pushToast(i18nText("common.0068"), 'success')
      await store.loadMuseNativeTasks()
    } catch (err) {
      store.pushToast(err instanceof ApiError ? err.message : i18nText("common.0069"), 'error')
    }
  }

  async function jumpToPendingApproval() {
    const first = store.pendingInteractions[0]
    if (!first) return store.pushToast(i18nText("tasks.0088"))
    await store.selectChannel(first.channel_id)
  }

  return {
    onSendMessage, onStopGenerating, onClearChannel, onDeleteChannel, onToggleMute,
    onChooseOption, onDeleteMessage, onRetryMessage, onSecretSent, onRespondInteraction,
    onPinContext, onPinMessage, onDeleteContext, onCancelTask, onReassignTask,
    onControlMuseTask, onClearExpiredMuseTasks, jumpToPendingApproval,
  }
}
