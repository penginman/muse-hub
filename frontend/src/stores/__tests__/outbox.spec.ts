import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { ApiError } from '@/api/client'
import { OUTBOX_KEY, isDefinitiveRejection, useOutboxStore } from '@/stores/outbox'

describe('offline outbox', () => {
  beforeEach(() => {
    localStorage.clear()
    setActivePinia(createPinia())
  })

  it('入队持久化，刷新（新 store）后仍在', () => {
    const outbox = useOutboxStore()
    outbox.enqueue({ channelId: 1, content: '离线消息', mode: 'chat', attachmentIds: ['f1'], baselineMessageId: 9 })
    expect(JSON.parse(localStorage.getItem(OUTBOX_KEY)!)).toHaveLength(1)

    setActivePinia(createPinia())
    const restored = useOutboxStore()
    expect(restored.pendingCount).toBe(1)
    expect(restored.entries[0]).toMatchObject({ content: '离线消息', baselineMessageId: 9, attempts: 0 })
    expect(restored.pendingForChannel(1)).toBe(1)
    expect(restored.pendingForChannel(2)).toBe(0)
  })

  it('flush 按 FIFO 发送并清空队列', async () => {
    const outbox = useOutboxStore()
    outbox.enqueue({ channelId: 1, content: '一', mode: 'chat', attachmentIds: [] })
    outbox.enqueue({ channelId: 1, content: '二', mode: 'discuss', attachmentIds: [] })
    const sent: string[] = []
    const result = await outbox.flush(async (e) => { sent.push(e.content) })
    expect(sent).toEqual(['一', '二'])
    expect(result).toMatchObject({ sent: 2, remaining: 0 })
    expect(localStorage.getItem(OUTBOX_KEY)).toBeNull()
  })

  it('瞬时失败停在队首保序，attempts 在发送前已落盘', async () => {
    const outbox = useOutboxStore()
    outbox.enqueue({ channelId: 1, content: '一', mode: 'chat', attachmentIds: [] })
    outbox.enqueue({ channelId: 1, content: '二', mode: 'chat', attachmentIds: [] })
    const result = await outbox.flush(async () => {
      // Mid-send crash safety: the attempt is already persisted.
      expect(JSON.parse(localStorage.getItem(OUTBOX_KEY)!)[0].attempts).toBe(1)
      throw new TypeError('network down')
    })
    expect(result).toMatchObject({ sent: 0, remaining: 2 })
    expect(outbox.entries.map((e) => e.content)).toEqual(['一', '二'])
  })

  it('已尝试条目先对账，已落地则不重发', async () => {
    const outbox = useOutboxStore()
    outbox.enqueue({ channelId: 1, content: '可能已发', mode: 'chat', attachmentIds: [], attempted: true })
    const send = vi.fn(async () => {})
    const result = await outbox.flush(send, async () => true)
    expect(send).not.toHaveBeenCalled()
    expect(result).toMatchObject({ sent: 1, remaining: 0 })
  })

  it('4xx 明确拒绝移出队列并上报，后续条目继续', async () => {
    const outbox = useOutboxStore()
    outbox.enqueue({ channelId: 1, content: '坏消息', mode: 'chat', attachmentIds: [] })
    outbox.enqueue({ channelId: 1, content: '好消息', mode: 'chat', attachmentIds: [] })
    const result = await outbox.flush(async (e) => {
      if (e.content === '坏消息') throw new ApiError('内容不合法', 400)
    })
    expect(result.sent).toBe(1)
    expect(result.dropped).toHaveLength(1)
    expect(result.remaining).toBe(0)
  })

  it('isDefinitiveRejection 只认不可重试的 4xx', () => {
    expect(isDefinitiveRejection(new ApiError('x', 400))).toBe(true)
    expect(isDefinitiveRejection(new ApiError('x', 401))).toBe(false)
    expect(isDefinitiveRejection(new ApiError('x', 429))).toBe(false)
    expect(isDefinitiveRejection(new ApiError('x', 500))).toBe(false)
    expect(isDefinitiveRejection(new TypeError('offline'))).toBe(false)
  })

  it('flush 跳过不属于当前账号的条目且保留队列', async () => {
    const outbox = useOutboxStore()
    outbox.enqueue({ channelId: 1, content: '别人的', mode: 'chat', attachmentIds: [], owner: 'alice' })
    outbox.enqueue({ channelId: 1, content: '我的', mode: 'chat', attachmentIds: [], owner: 'bob' })
    const sent: string[] = []
    const result = await outbox.flush(
      async (e) => { sent.push(e.content) },
      undefined,
      (e) => !e.owner || e.owner === 'bob',
    )
    expect(sent).toEqual(['我的'])
    expect(result.remaining).toBe(1)
    expect(outbox.pendingForChannel(1, 'bob')).toBe(0)
    expect(outbox.pendingForChannel(1, 'alice')).toBe(1)
  })

  it('损坏的持久化数据不炸 store', () => {
    localStorage.setItem(OUTBOX_KEY, '{not json')
    setActivePinia(createPinia())
    expect(useOutboxStore().pendingCount).toBe(0)
  })
})
