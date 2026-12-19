import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, shallowMount } from '@vue/test-utils'
import ChatMessageFeed from '@/components/chat/ChatMessageFeed.vue'
import type { MessageOut } from '@/types/muse'

const CHANNEL = {
  id: 1, slug: 'g', name: '群聊', topic: '', channel_type: 'group' as const,
  dm_agent_id: null, is_muted: false, max_hops: 6, created_at: '2026-01-01T00:00:00Z', members: [],
}

function message(id: number, content = `消息 ${id}`): MessageOut {
  return {
    id, channel_id: 1, thread_id: null, sender_type: id % 2 ? 'human' : 'agent',
    sender_id: id % 2 ? null : 7, sender_name: id % 2 ? '我' : 'Muse',
    msg_type: 'chat', content, mentions: [], task_id: null, hop_count: 0,
    created_at: '2026-01-01T00:00:00Z',
  }
}

const rect = (top: number, height: number) => ({
  top, bottom: top + height, height, left: 0, right: 320, width: 320, x: 0, y: top,
  toJSON: () => ({}),
}) as DOMRect

describe('ChatMessageFeed 滚动锚点', () => {
  let feed: HTMLElement
  let rootEl: HTMLElement | null = null

  beforeEach(() => {
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
      if (this.dataset?.msgId) {
        const nodes = Array.from(rootEl?.querySelectorAll('[data-msg-id]') ?? [])
        return rect(nodes.indexOf(this) * 100 - (feed?.scrollTop ?? 0), 100)
      }
      return rect(0, 500)
    })
  })

  afterEach(() => vi.restoreAllMocks())

  async function mountFeed(messages: MessageOut[]) {
    const wrapper = shallowMount(ChatMessageFeed, {
      props: {
        messages, channel: CHANNEL, agents: [], tasks: [], interactions: [],
        ownerName: '我',
      },
      global: {
        stubs: {
          MessageBubble: true, FeishuCard: true, OnboardingGuideCard: true,
          YoloNoticePill: true, ChatScrollControls: true,
        },
      },
    })
    await flushPromises()
    rootEl = wrapper.element as HTMLElement
    feed = wrapper.get('[data-testid="chat-feed"]').element as HTMLElement
    Object.defineProperty(feed, 'scrollHeight', { configurable: true, value: 2000 })
    Object.defineProperty(feed, 'clientHeight', { configurable: true, value: 500 })
    const setScroll = (value: number) => {
      feed.scrollTop = value
    }
    return { wrapper, setScroll }
  }

  it('用户上滑后流式追加正文不抢滚动位置', async () => {
    const messages = Array.from({ length: 20 }, (_, i) => message(i + 1))
    const { wrapper, setScroll } = await mountFeed(messages)
    setScroll(400)
    await wrapper.get('[data-testid="chat-feed"]').trigger('scroll')
    expect((wrapper.vm as unknown as { firstVisibleId: () => number }).firstVisibleId()).toBe(5)

    await wrapper.setProps({ messages: [...messages.slice(0, -1), message(20, '流式新增的正文内容')] })
    await flushPromises()

    expect(feed.scrollTop).toBe(400)
    expect((wrapper.vm as unknown as { isNearBottom: boolean }).isNearBottom).toBe(false)
    wrapper.unmount()
  })

  it('加载旧消息后首条可见消息 ID 与相对偏移保持不变', async () => {
    const messages = Array.from({ length: 20 }, (_, i) => message(i + 1))
    const { wrapper, setScroll } = await mountFeed(messages)
    setScroll(400)
    await wrapper.get('[data-testid="chat-feed"]').trigger('scroll')
    expect((wrapper.vm as unknown as { firstVisibleId: () => number }).firstVisibleId()).toBe(5)

    await wrapper.setProps({ messages: [message(21), message(22), ...messages] })
    await flushPromises()

    const vm = wrapper.vm as unknown as { firstVisibleId: () => number }
    expect(vm.firstVisibleId()).toBe(5)
    expect(feed.scrollTop).toBe(600)
    wrapper.unmount()
  })

  it('贴底时新回复仍自动跟随到底部', async () => {
    const messages = Array.from({ length: 20 }, (_, i) => message(i + 1))
    const { wrapper, setScroll } = await mountFeed(messages)
    setScroll(1500)
    await wrapper.get('[data-testid="chat-feed"]').trigger('scroll')

    await wrapper.setProps({ messages: [...messages, message(21, '最终回复')] })
    await flushPromises()

    expect(feed.scrollTop).toBe(2000)
    wrapper.unmount()
  })

  it('长列表只渲染窗口内消息，spacer 占位其余高度', async () => {
    const messages = Array.from({ length: 200 }, (_, i) => message(i + 1))
    const { wrapper } = await mountFeed(messages)
    const rendered = wrapper.findAll('[data-msg-id]')
    expect(rendered.length).toBeGreaterThan(0)
    expect(rendered.length).toBeLessThan(60)
    expect(wrapper.find('[data-testid="virtual-bottom-spacer"]').exists()).toBe(true)
    const range = (wrapper.vm as unknown as { renderedRange: () => { start: number; end: number; total: number } }).renderedRange()
    expect(range.total).toBe(200)
    expect(range.end - range.start).toBe(rendered.length)
    wrapper.unmount()
  })

  it('滚动到中部窗口随之移动，jumpToMessage 能跳到未渲染消息', async () => {
    const messages = Array.from({ length: 200 }, (_, i) => message(i + 1))
    const { wrapper, setScroll } = await mountFeed(messages)
    setScroll(9000)
    await wrapper.get('[data-testid="chat-feed"]').trigger('scroll')
    await flushPromises()
    const range = (wrapper.vm as unknown as { renderedRange: () => { start: number; end: number } }).renderedRange()
    expect(range.start).toBeGreaterThan(50)
    expect(wrapper.find('[data-msg-id="1"]').exists()).toBe(false)

    ;(wrapper.vm as unknown as { jumpToMessage: (id: number) => void }).jumpToMessage(10)
    await flushPromises()
    expect(wrapper.find('[data-msg-id="10"]').exists()).toBe(true)
    wrapper.unmount()
  })
})
