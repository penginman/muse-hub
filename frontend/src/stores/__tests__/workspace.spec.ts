import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

const { channelApi, agentApi, interactionApi, taskApi } = vi.hoisted(() => ({
  channelApi: {
    list: vi.fn(),
    listMessages: vi.fn(),
    postMessage: vi.fn(),
    getContext: vi.fn(),
    getOrCreateDm: vi.fn(),
  },
  agentApi: { list: vi.fn() },
  interactionApi: { list: vi.fn() },
  taskApi: { list: vi.fn(), listMuseNative: vi.fn() },
}))

vi.mock('@/api/channels', () => ({ channelApi }))
vi.mock('@/api/agents', () => ({ agentApi }))
vi.mock('@/api/interactions', () => ({ interactionApi }))
vi.mock('@/api/tasks', () => ({ taskApi }))

import { useWorkspaceStore } from '@/stores/workspace'
import { useOutboxStore } from '@/stores/outbox'

describe('workspace store 部分失败容错', () => {
  beforeEach(() => {
    localStorage.clear()
    setActivePinia(createPinia())
    vi.clearAllMocks()
    taskApi.listMuseNative.mockResolvedValue({ items: [] })
  })

  it('上下文失败时仍保留任务与消息', async () => {
    channelApi.listMessages.mockResolvedValue({ items: [{ id: 1, sender_name: 'a', content: 'hi' }], has_more: false })
    taskApi.list.mockResolvedValue({ items: [{ id: 7, title: 'task' }] })
    channelApi.getContext.mockRejectedValue(new Error('context down'))
    interactionApi.list.mockResolvedValue({ items: [] })
    const store = useWorkspaceStore()
    store.activeChannelId = 1

    await (store as unknown as { loadActiveChannelData: (id: number) => Promise<void> }).loadActiveChannelData(1)

    expect(store.tasks).toEqual([{ id: 7, title: 'task' }])
    expect(store.messages).toEqual([{ id: 1, sender_name: 'a', content: 'hi' }])
    expect(store.contextBundle).toBeNull()
  })

  it('刷新时渠道列表失败不影响 agent 列表', async () => {
    channelApi.list.mockRejectedValue(new Error('channels down'))
    agentApi.list.mockResolvedValue({ items: [{ id: 3 }] })
    interactionApi.list.mockResolvedValue({ items: [] })
    const store = useWorkspaceStore()

    await store.refreshAll()

    expect(store.agents).toEqual([{ id: 3 }])
  })

  it('切换频道时立刻清空旧消息，且旧频道晚返回不覆盖新频道', async () => {
    let resolveSlow!: (v: { items: Array<{ id: number; sender_name: string; content: string }>; has_more: boolean }) => void
    const slowPromise = new Promise<{ items: Array<{ id: number; sender_name: string; content: string }>; has_more: boolean }>((r) => {
      resolveSlow = r
    })
    channelApi.listMessages
      .mockReturnValueOnce(slowPromise)
      .mockResolvedValueOnce({ items: [{ id: 20, sender_name: 'bot2', content: 'new channel' }], has_more: false })
    taskApi.list.mockResolvedValue({ items: [] })
    channelApi.getContext.mockResolvedValue(null)
    interactionApi.list.mockResolvedValue({ items: [] })

    const store = useWorkspaceStore()
    store.activeChannelId = 1
    store.messages = [{ id: 1, sender_name: 'old', content: 'stale' } as never]

    const p1 = store.selectChannel(2)
    expect(store.messages).toEqual([])
    const p2 = store.selectChannel(3)
    await p2
    expect(store.messages.map((m) => m.id)).toEqual([20])

    resolveSlow({ items: [{ id: 10, sender_name: 'bot1', content: 'late' }], has_more: false })
    await p1
    expect(store.activeChannelId).toBe(3)
    expect(store.messages.map((m) => m.id)).toEqual([20])
  })

  it('agent.updated 广播同步更新 agents 与频道成员副本的自定义头像', () => {
    const store = useWorkspaceStore()
    store.agents = [{ id: 3, custom_avatar_url: null } as never]
    store.channels = [{
      id: 1,
      members: [{ agent_id: 3, custom_avatar_url: null }, { agent_id: 4, custom_avatar_url: null }],
    } as never]

    store.handleWsEvent({
      channel_id: 1,
      kind: 'agent.updated',
      payload: { agent_id: 3, custom_avatar_url: '/api/agents/3/custom-avatar?v=2' },
    } as never)

    expect(store.agents[0].custom_avatar_url).toBe('/api/agents/3/custom-avatar?v=2')
    expect(store.channels[0].members[0].custom_avatar_url).toBe('/api/agents/3/custom-avatar?v=2')
    expect(store.channels[0].members[1].custom_avatar_url).toBeNull()
  })

  it('ticket.updated 只为当前频道 bump 任务单刷新序号', () => {
    const store = useWorkspaceStore()
    store.activeChannelId = 7
    store.handleWsEvent({ channel_id: 7, kind: 'ticket.updated', payload: { id: 14 } })
    store.handleWsEvent({ channel_id: 8, kind: 'ticket.updated', payload: { id: 15 } })
    store.handleWsEvent({ channel_id: 7, kind: 'ticket.created', payload: { id: 16 } })
    expect(store.ticketRefreshSeq).toBe(2)
  })

  it('删除消息和清空频道同步缓存，切回不诈尸', async () => {
    const msg = { id: 1, sender_name: 'a', content: 'hi' } as never
    channelApi.listMessages.mockResolvedValue({ items: [msg], has_more: false })
    taskApi.list.mockResolvedValue({ items: [] })
    channelApi.getContext.mockResolvedValue(null)
    interactionApi.list.mockResolvedValue({ items: [] })
    const store = useWorkspaceStore()
    await store.selectChannel(1)
    store.handleWsEvent({ channel_id: 1, kind: 'message.deleted', payload: { id: 1 } })
    expect(store.messages).toEqual([])
    const back = store.selectChannel(1)
    expect(store.messages).toEqual([])
    await back
    store.upsertMessage(1, msg)
    store.handleWsEvent({ channel_id: 1, kind: 'channel.cleared', payload: {} })
    expect(store.messages).toEqual([])
    expect(store.hasMoreMessages).toBe(false)
  })

  it('首次切入未缓存频道时 loadingMessages 为 true，拉取完自动为 false', async () => {
    let resolve!: (v: { items: never[]; has_more: boolean }) => void
    channelApi.listMessages.mockReturnValue(new Promise((r) => { resolve = r }))
    taskApi.list.mockResolvedValue({ items: [] })
    channelApi.getContext.mockResolvedValue(null)
    interactionApi.list.mockResolvedValue({ items: [] })
    const store = useWorkspaceStore()
    const pending = store.selectChannel(2)
    expect(store.loadingMessages).toBe(true)
    resolve({ items: [], has_more: false })
    await pending
    expect(store.loadingMessages).toBe(false)
  })

  it('outbox flush 对账：已尝试且已落地的消息不重发，未落地的补发', async () => {
    const store = useWorkspaceStore()
    store.activeChannelId = 1
    const outbox = useOutboxStore()
    outbox.enqueue({
      channelId: 1, content: '已落地', mode: 'chat', attachmentIds: [],
      baselineMessageId: 50, attempted: true,
    })
    outbox.enqueue({
      channelId: 1, content: '未落地', mode: 'chat', attachmentIds: [],
      baselineMessageId: 50, attempted: true,
    })
    channelApi.listMessages.mockResolvedValue({
      items: [{
        id: 51, channel_id: 1, sender_type: 'human', sender_name: '我',
        content: '已落地', created_at: '2026-01-01T00:00:00Z', meta: {},
      }],
      has_more: false,
    })
    channelApi.postMessage.mockResolvedValue({
      id: 52, channel_id: 1, sender_type: 'human', sender_name: '我',
      content: '未落地', created_at: '2026-01-01T00:01:00Z', meta: {},
    })

    await store.flushOutbox()

    expect(channelApi.postMessage).toHaveBeenCalledOnce()
    expect(channelApi.postMessage).toHaveBeenCalledWith(1, '未落地', 'chat', [])
    expect(outbox.pendingCount).toBe(0)
    expect(store.messages.map((m) => m.id)).toEqual(expect.arrayContaining([51, 52]))
  })
})
