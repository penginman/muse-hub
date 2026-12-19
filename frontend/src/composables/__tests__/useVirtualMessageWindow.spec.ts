import { describe, expect, it, vi } from 'vitest'
import { ref } from 'vue'
import { useVirtualMessageWindow } from '@/composables/useVirtualMessageWindow'
import type { MessageOut } from '@/types/muse'

function message(id: number): MessageOut {
  return {
    id, channel_id: 1, thread_id: null, sender_type: 'agent',
    sender_id: 7, sender_name: 'Muse', msg_type: 'chat',
    content: `消息 ${id}`, mentions: [], task_id: null, hop_count: 0,
    created_at: '2026-01-01T00:00:00Z',
  }
}

function setup(count: number, overrides: Partial<Parameters<typeof useVirtualMessageWindow>[0]> = {}) {
  const messages = ref(Array.from({ length: count }, (_, i) => message(i + 1)))
  const feedRef = ref<HTMLElement | null>(null)
  const onScrollCompensated = vi.fn()
  const win = useVirtualMessageWindow({
    messages: () => messages.value,
    isGrouped: () => false,
    showDateDivider: (idx) => idx === 0,
    feedRef,
    messageNodes: () => [],
    isStickToBottom: () => false,
    onScrollCompensated,
    ...overrides,
  })
  return { messages, feedRef, onScrollCompensated, win }
}

describe('useVirtualMessageWindow', () => {
  it('阈值以下不启用虚拟化，全量可见', () => {
    const { win } = setup(90)
    expect(win.virtualEnabled.value).toBe(false)
    expect(win.windowRange.value).toEqual({ start: 0, end: 90, topSpacer: 0, bottomSpacer: 0, totalHeight: 0 })
    expect(win.visibleMessages.value).toHaveLength(90)
    expect(win.visibleMessages.value[89]).toEqual({ msg: expect.objectContaining({ id: 90 }), idx: 89 })
  })

  it('阈值以上只给窗口内消息，滚动后窗口移动', () => {
    const { win } = setup(200)
    expect(win.virtualEnabled.value).toBe(true)
    expect(win.visibleMessages.value.length).toBeLessThan(60)
    expect(win.windowRange.value.bottomSpacer).toBeGreaterThan(0)

    win.scrollTopState.value = 9000
    expect(win.windowRange.value.start).toBeGreaterThan(50)
    expect(win.windowRange.value.topSpacer).toBeGreaterThan(0)
    expect(win.visibleMessages.value[0].idx).toBe(win.windowRange.value.start)
  })

  it('measureRows 用实测高度更新 itemHeights 并补偿视口上方增高', () => {
    const feed = document.createElement('div')
    feed.scrollTop = 5000
    vi.spyOn(feed, 'getBoundingClientRect').mockReturnValue({ top: 0, bottom: 500 } as DOMRect)
    const node = document.createElement('div')
    node.dataset.msgId = '1'
    Object.defineProperty(node, 'offsetHeight', { value: 300 })
    // Row sits wholly above the viewport.
    vi.spyOn(node, 'getBoundingClientRect').mockReturnValue({ top: -300, bottom: -1 } as DOMRect)

    const { win, feedRef, onScrollCompensated } = setup(200, { messageNodes: () => [node] })
    feedRef.value = feed
    const estimated = win.itemHeights.value[0]
    win.measureRows()

    // First row carries the date divider (44) on top of measured height.
    expect(win.itemHeights.value[0]).toBe(344)
    expect(feed.scrollTop).toBe(5000 + (344 - estimated))
    expect(win.scrollTopState.value).toBe(feed.scrollTop)
    expect(onScrollCompensated).toHaveBeenCalledWith(feed.scrollTop)
  })

  it('贴底时 measureRows 不补偿滚动位置', () => {
    const feed = document.createElement('div')
    feed.scrollTop = 5000
    vi.spyOn(feed, 'getBoundingClientRect').mockReturnValue({ top: 0, bottom: 500 } as DOMRect)
    const node = document.createElement('div')
    node.dataset.msgId = '1'
    Object.defineProperty(node, 'offsetHeight', { value: 300 })
    vi.spyOn(node, 'getBoundingClientRect').mockReturnValue({ top: -300, bottom: -1 } as DOMRect)

    const { win, feedRef, onScrollCompensated } = setup(200, {
      messageNodes: () => [node],
      isStickToBottom: () => true,
    })
    feedRef.value = feed
    win.measureRows()

    expect(win.itemHeights.value[0]).toBe(344)
    expect(feed.scrollTop).toBe(5000)
    expect(onScrollCompensated).not.toHaveBeenCalled()
  })
})
