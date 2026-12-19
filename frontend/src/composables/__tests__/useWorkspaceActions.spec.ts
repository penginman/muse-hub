import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

const { channelApi, confirmDialog } = vi.hoisted(() => ({
  channelApi: { clearMessages: vi.fn(), remove: vi.fn(), postMessage: vi.fn(), listMessages: vi.fn() },
  confirmDialog: vi.fn(),
}))

vi.mock('@/api/channels', () => ({ channelApi }))
vi.mock('@/api/interactions', () => ({ interactionApi: {} }))
vi.mock('@/api/messages', () => ({ messageApi: {} }))
vi.mock('@/api/tasks', () => ({ taskApi: {} }))
vi.mock('@/composables/useConfirm', () => ({ confirmDialog }))

import { useWorkspaceStore } from '@/stores/workspace'
import { useWorkspaceActions } from '@/composables/useWorkspaceActions'
import { useOutboxStore } from '@/stores/outbox'
import { ApiError } from '@/api/client'

describe('useWorkspaceActions 确认框目标捕获', () => {
  beforeEach(() => {
    localStorage.clear()
    Object.defineProperty(window.navigator, 'onLine', { value: true, configurable: true })
    setActivePinia(createPinia())
    vi.clearAllMocks()
    channelApi.clearMessages.mockResolvedValue({})
    channelApi.remove.mockResolvedValue({})
  })

  function seedChannels() {
    const store = useWorkspaceStore()
    store.channels = [
      { id: 1, name: '甲频道', members: [] },
      { id: 2, name: '乙频道', members: [] },
    ] as never
    store.activeChannelId = 1
    return store
  }

  it('清空确认期间切频道，仍清确认时那个频道，不误清新频道', async () => {
    const store = seedChannels()
    let resolveConfirm!: (value: boolean) => void
    confirmDialog.mockReturnValue(new Promise<boolean>((resolve) => { resolveConfirm = resolve }))

    const actions = useWorkspaceActions()
    const pending = actions.onClearChannel()
    // User switches channel while the confirm dialog is open.
    store.activeChannelId = 2
    resolveConfirm(true)
    await pending

    expect(channelApi.clearMessages).toHaveBeenCalledWith(1, true)
    expect(channelApi.clearMessages).not.toHaveBeenCalledWith(2, true)
  })

  it('删除确认期间切频道，删的是确认时那个频道且不清空当前选择', async () => {
    const store = seedChannels()
    store.refreshAll = vi.fn(async () => {}) as never
    let resolveConfirm!: (value: boolean) => void
    confirmDialog.mockReturnValue(new Promise<boolean>((resolve) => { resolveConfirm = resolve }))

    const actions = useWorkspaceActions()
    const pending = actions.onDeleteChannel()
    store.activeChannelId = 2
    resolveConfirm(true)
    await pending

    expect(channelApi.remove).toHaveBeenCalledWith(1)
    expect(store.activeChannelId).toBe(2)
  })

  it('离线发送进 outbox 并回调 onQueued，不走失败路径', async () => {
    const store = seedChannels()
    Object.defineProperty(window.navigator, 'onLine', { value: false, configurable: true })
    const onFail = vi.fn()
    const onQueued = vi.fn()
    await useWorkspaceActions().onSendMessage({
      content: '离线见', mode: 'chat', attachmentIds: [], onFail, onQueued,
    })
    expect(channelApi.postMessage).not.toHaveBeenCalled()
    expect(onQueued).toHaveBeenCalledOnce()
    expect(onFail).not.toHaveBeenCalled()
    expect(useOutboxStore().entries[0]).toMatchObject({ channelId: 1, content: '离线见', attempts: 0 })
    expect(store.toasts[store.toasts.length - 1]?.text).toContain('待发送队列')
  })

  it('网络失败进 outbox 且标记已尝试（flush 先对账防重复）', async () => {
    seedChannels()
    channelApi.postMessage.mockRejectedValue(new TypeError('network down'))
    channelApi.listMessages.mockRejectedValue(new TypeError('network down'))
    const onQueued = vi.fn()
    await useWorkspaceActions().onSendMessage({
      content: '可能已落地', mode: 'chat', attachmentIds: [], onQueued,
    })
    expect(onQueued).toHaveBeenCalledOnce()
    expect(useOutboxStore().entries[0]).toMatchObject({ content: '可能已落地', attempts: 1 })
  })

  it('4xx 明确拒绝不进队列，走原失败回调', async () => {
    seedChannels()
    channelApi.postMessage.mockRejectedValue(new ApiError('内容不合法', 400))
    const onFail = vi.fn()
    const onQueued = vi.fn()
    await useWorkspaceActions().onSendMessage({
      content: '坏消息', mode: 'chat', attachmentIds: [], onFail, onQueued,
    })
    expect(onFail).toHaveBeenCalledOnce()
    expect(onQueued).not.toHaveBeenCalled()
    expect(useOutboxStore().pendingCount).toBe(0)
  })

  it('队列非空时新消息排队尾，flush 按序发出不超车', async () => {
    seedChannels()
    const outbox = useOutboxStore()
    outbox.enqueue({ channelId: 1, content: '旧的', mode: 'chat', attachmentIds: [] })
    channelApi.postMessage.mockImplementation(async (_id: number, content: string) => ({
      id: content === '旧的' ? 101 : 102, channel_id: 1, sender_type: 'human',
      sender_name: '我', content, created_at: '2026-01-01T00:00:00Z',
    }))
    await useWorkspaceActions().onSendMessage({
      content: '新的', mode: 'chat', attachmentIds: [], onQueued: vi.fn(),
    })
    await vi.waitFor(() => expect(outbox.pendingCount).toBe(0))
    expect(channelApi.postMessage.mock.calls.map((c: unknown[]) => c[1])).toEqual(['旧的', '新的'])
  })
})
