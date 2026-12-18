import { flushPromises, mount } from '@vue/test-utils'
import { defineComponent, h, ref } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import AdminMentionsButton from '@/components/chat/AdminMentionsButton.vue'
import { parseMarkdownBlocks } from '@/utils/markdown'
import { useLiveRuns } from '@/composables/useLiveRuns'
import type { AgentOut } from '@/types/muse'

const { listMine, markRead, markAllRead, liveStatus } = vi.hoisted(() => ({
  listMine: vi.fn(), markRead: vi.fn(), markAllRead: vi.fn(), liveStatus: vi.fn(),
}))
vi.mock('@/api/mentions', async (importOriginal) => {
  const original = await importOriginal<typeof import('@/api/mentions')>()
  return { ...original, mentionApi: { listMine, markRead, markAllRead } }
})
vi.mock('@/api/channels', () => ({ channelApi: { liveStatus } }))

describe('frontend perf', () => {
  beforeEach(() => {
    listMine.mockReset(); liveStatus.mockReset()
    vi.useRealTimers()
  })
  afterEach(() => vi.useRealTimers())

  it('markdown 解析结果缓存复用', () => {
    const first = parseMarkdownBlocks('**你好** @muse-63rw')
    const second = parseMarkdownBlocks('**你好** @muse-63rw')
    expect(second).toBe(first)
  })

  it('@我的角标刷新防抖合并突发消息', async () => {
    listMine.mockResolvedValue({ items: [], unreadCount: 0 })
    const wrapper = mount(AdminMentionsButton, { props: { channelId: 7, refreshKey: 0 } })
    await flushPromises()
    expect(listMine).toHaveBeenCalledTimes(1)
    vi.useFakeTimers()
    await wrapper.setProps({ refreshKey: 1 })
    await wrapper.setProps({ refreshKey: 2 })
    await wrapper.setProps({ refreshKey: 3 })
    expect(listMine).toHaveBeenCalledTimes(1)
    await vi.advanceTimersByTimeAsync(750)
    expect(listMine).toHaveBeenCalledTimes(2)
    wrapper.unmount()
  })

  it('两个 live-runs 消费者共享同一次轮询请求', async () => {
    liveStatus.mockResolvedValue({ channel_id: 9, items: [], total: 0 })
    const members = ref<AgentOut[]>([{
      id: 1, handle: 'muse-a', display_name: 'A', status: 'working', current_step: '干活中',
    } as AgentOut])
    const Host = defineComponent({
      setup() {
        useLiveRuns({ channelId: () => 9, members: () => members.value })
        useLiveRuns({ channelId: () => 9, members: () => members.value })
        return () => h('div')
      },
    })
    const wrapper = mount(Host)
    await flushPromises()
    expect(liveStatus).toHaveBeenCalledTimes(1)
    wrapper.unmount()
  })

  it('打字中间串不进 markdown 缓存，完整消息才缓存', () => {
    const partial1 = parseMarkdownBlocks('中间串测试 **未完', { cache: false })
    const partial2 = parseMarkdownBlocks('中间串测试 **未完', { cache: false })
    expect(partial2).not.toBe(partial1)
    const complete1 = parseMarkdownBlocks('中间串测试 **未完')
    const complete2 = parseMarkdownBlocks('中间串测试 **未完')
    expect(complete2).toBe(complete1)
    expect(complete1).not.toBe(partial1)
  })
})
