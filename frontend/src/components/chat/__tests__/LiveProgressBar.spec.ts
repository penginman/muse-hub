import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import LiveProgressBar from '@/components/chat/LiveProgressBar.vue'
import type { AgentOut, MessageOut } from '@/types/muse'

const { liveStatus } = vi.hoisted(() => ({ liveStatus: vi.fn() }))
vi.mock('@/api/channels', () => ({ channelApi: { liveStatus } }))
import { clearLiveRunsFetchCache } from '@/composables/useLiveRuns'

const agent = (id: number, displayName: string, status = 'working') => ({
  id, handle: `muse-${id}`, display_name: displayName, role: 'dev',
  transport: 'muse_direct', status, current_step: '正在思考回复',
}) as AgentOut

const run = (runId: number, agentId: number, status = 'running') => ({
  run_id: runId, agent_id: agentId, handle: `muse-${agentId}`, status,
  queue_position: status === 'queued' ? 2 : 1,
  current_step: '正在思考回复', started_at: '2026-12-14T10:00:00',
  elapsed_seconds: 3, stalled: false, browser_url: null, browser_title: null, recent_steps: [],
})

const message = (createdAt: string): MessageOut => ({
  id: 9, channel_id: 1, thread_id: null, sender_type: 'agent', sender_id: 1,
  sender_name: '阿枢', msg_type: 'chat', content: '最终回复', mentions: [],
  task_id: null, hop_count: 0, created_at: createdAt,
})

describe('LiveProgressBar 极简执行指示', () => {
  beforeEach(() => {
    clearLiveRunsFetchCache()
    liveStatus.mockResolvedValue({ items: [run(7, 1)], total: 1 })
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.clearAllMocks()
  })

  it('只显示一行「谁正在处理」，点击打开动态，不再显示步骤与停止按钮', async () => {
    const wrapper = mount(LiveProgressBar, {
      props: { channelId: 1, members: [agent(1, '阿枢')], messages: [] },
    })
    await flushPromises()
    expect(wrapper.text()).toContain('阿枢正在处理…')
    expect(wrapper.text()).not.toContain('正在思考回复')
    expect(wrapper.text()).not.toContain('停止')
    expect(wrapper.findAll('button')).toHaveLength(1)
    await wrapper.get('button').trigger('click')
    expect(wrapper.emitted('openActivity')).toHaveLength(1)
    wrapper.unmount()
  })

  it('多人执行时合并为一行', async () => {
    liveStatus.mockResolvedValue({ items: [run(7, 1), run(8, 2), run(9, 3, 'queued')], total: 3 })
    const wrapper = mount(LiveProgressBar, {
      props: { channelId: 1, members: [agent(1, '阿枢'), agent(2, '星火'), agent(3, '阿拓')], messages: [] },
    })
    await flushPromises()
    expect(wrapper.text()).toContain('阿枢、星火等3人正在处理…')
    wrapper.unmount()
  })

  it('等审批时显示等待审批', async () => {
    liveStatus.mockResolvedValue({ items: [run(7, 1, 'waiting_approval')], total: 1 })
    const wrapper = mount(LiveProgressBar, {
      props: { channelId: 1, members: [agent(1, '阿枢', 'waiting_human')], messages: [] },
    })
    await flushPromises()
    expect(wrapper.text()).toContain('阿枢等待审批…')
    wrapper.unmount()
  })

  it('最终消息已到达时不再显示同一 Agent 的指示', async () => {
    const wrapper = mount(LiveProgressBar, {
      props: { channelId: 1, members: [agent(1, '阿枢')], messages: [] },
    })
    await flushPromises()
    expect(wrapper.text()).toContain('阿枢正在处理…')
    await wrapper.setProps({ messages: [message('2026-12-14T10:00:05')] })
    await flushPromises()
    expect(wrapper.text()).not.toContain('阿枢正在处理…')
    wrapper.unmount()
  })
})
