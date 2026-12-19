import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

const { channelApi, confirmDialog } = vi.hoisted(() => ({
  channelApi: { clearMessages: vi.fn(), remove: vi.fn() },
  confirmDialog: vi.fn(),
}))

vi.mock('@/api/channels', () => ({ channelApi }))
vi.mock('@/api/interactions', () => ({ interactionApi: {} }))
vi.mock('@/api/messages', () => ({ messageApi: {} }))
vi.mock('@/api/tasks', () => ({ taskApi: {} }))
vi.mock('@/composables/useConfirm', () => ({ confirmDialog }))

import { useWorkspaceStore } from '@/stores/workspace'
import { useWorkspaceActions } from '@/composables/useWorkspaceActions'

describe('useWorkspaceActions 确认框目标捕获', () => {
  beforeEach(() => {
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
})
