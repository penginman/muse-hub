import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import ExecutionStatusPane from '@/components/tasks/ExecutionStatusPane.vue'
import type { AgentOut } from '@/types/muse'

const { liveStatus } = vi.hoisted(() => ({ liveStatus: vi.fn() }))
vi.mock('@/api/channels', () => ({ channelApi: { liveStatus } }))
import { clearLiveRunsFetchCache } from '@/composables/useLiveRuns'

const agent = (id: number, displayName: string) => ({
  id, handle: `muse-${id}`, display_name: displayName, role: 'dev',
  transport: 'muse_direct', status: 'working', current_step: '',
}) as AgentOut

const run = (overrides: Record<string, unknown>) => ({
  run_id: 1, agent_id: 1, handle: 'muse-1', status: 'running', queue_position: 1,
  current_step: '正在改前端', started_at: '2026-12-18T02:00:00', elapsed_seconds: 65,
  stalled: false, browser_url: null, browser_title: null,
  recent_steps: [{ id: 1, step_no: 1, kind: 'tool', detail: { current_step: '读代码' }, created_at: null }],
  ...overrides,
})

describe('ExecutionStatusPane 执行动态', () => {
  beforeEach(() => {
    clearLiveRunsFetchCache()
    liveStatus.mockReset()
  })

  it('全队状态：执行中、排队位置、等审批与进度步骤', async () => {
    liveStatus.mockResolvedValue({
      items: [
        run({}),
        run({ run_id: 2, agent_id: 2, handle: 'muse-2', status: 'queued', queue_position: 2, current_step: '排队中（第 2 位）', recent_steps: [] }),
        run({ run_id: 3, agent_id: 3, handle: 'muse-3', status: 'waiting_approval', current_step: '等待批准', recent_steps: [] }),
      ],
      total: 3,
    })
    const wrapper = mount(ExecutionStatusPane, {
      props: { channelId: 1, agents: [agent(1, '阿枢'), agent(2, '星火'), agent(3, '阿拓')], messages: [] },
    })
    await flushPromises()
    expect(wrapper.text()).toContain('执行动态')
    expect(wrapper.text()).toContain('阿枢')
    expect(wrapper.text()).toContain('正在改前端')
    expect(wrapper.text()).toContain('1m05s')
    expect(wrapper.text()).toContain('排队第 2 位')
    expect(wrapper.text()).toContain('等审批')
    expect(wrapper.text()).toContain('全部停止')

    const stepButton = wrapper.findAll('button').find((button) => button.text().includes('正在改前端'))
    await stepButton!.trigger('click')
    expect(wrapper.text()).toContain('读代码')
    wrapper.unmount()
  })

  it('卡住时可看 VM，停止按钮只触发一次并进入停止中', async () => {
    liveStatus.mockResolvedValue({
      items: [run({ stalled: true, browser_url: 'https://example.com/page', browser_title: 'Example' })],
      total: 1,
    })
    const wrapper = mount(ExecutionStatusPane, {
      props: { channelId: 1, agents: [agent(1, '阿枢')], messages: [] },
    })
    await flushPromises()
    expect(wrapper.text()).toContain('可能卡住了')
    const vmButton = wrapper.findAll('button').find((button) => button.text().includes('看 VM'))
    await vmButton!.trigger('click')
    expect(wrapper.emitted('openVmScreen')?.[0]).toEqual([1])

    const stopButton = wrapper.findAll('button').find((button) => button.text().trim() === '停止')!
    await stopButton.trigger('click')
    await stopButton.trigger('click')
    expect(wrapper.emitted('stopGenerating')).toHaveLength(1)
    expect(stopButton.text()).toContain('停止中')
    wrapper.unmount()
  })

  it('无人执行时显示空闲', async () => {
    liveStatus.mockResolvedValue({ items: [], total: 0 })
    const wrapper = mount(ExecutionStatusPane, {
      props: { channelId: 1, agents: [{ ...agent(1, '阿枢'), status: 'idle' } as AgentOut], messages: [] },
    })
    await flushPromises()
    expect(wrapper.text()).toContain('暂无执行中的任务')
    expect(wrapper.text()).toContain('全队空闲')
    wrapper.unmount()
  })
})
