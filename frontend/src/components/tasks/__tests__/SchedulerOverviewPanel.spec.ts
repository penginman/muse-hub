import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import SchedulerOverviewPanel from '@/components/tasks/SchedulerOverviewPanel.vue'

const schedulerOverview = vi.fn()

vi.mock('@/api/tasks', () => ({
  taskApi: { schedulerOverview: (...args: unknown[]) => schedulerOverview(...args) },
}))

const overview = {
  total_ready: 2,
  total_blocked: 1,
  total_waiting_review: 1,
  channels: [
    { channel_id: 1, channel_name: '发布冲刺', channel_type: 'group', counts: { ready: 2, blocked: 1 }, next_task: null, recommended_agent_id: null, hint: '' },
    { channel_id: 2, channel_name: '设计评审', channel_type: 'group', counts: { ready: 0, blocked: 0 }, next_task: null, recommended_agent_id: null, hint: '' },
  ],
}

describe('SchedulerOverviewPanel', () => {
  beforeEach(() => schedulerOverview.mockReset())

  it('加载并展示跨频道队列', async () => {
    schedulerOverview.mockResolvedValueOnce(overview)
    const wrapper = mount(SchedulerOverviewPanel, { props: { channelId: 1 } })
    await flushPromises()
    expect(schedulerOverview).toHaveBeenCalled()
    expect(wrapper.text()).toContain('跨频道队列')
    expect(wrapper.text()).toContain('待派 2')
    expect(wrapper.text()).toContain('待审查 1')
    expect(wrapper.text()).toContain('发布冲刺')
  })

  it('接口失败时显示降级文案', async () => {
    schedulerOverview.mockRejectedValueOnce(new Error('offline'))
    const wrapper = mount(SchedulerOverviewPanel, { props: { channelId: 1 } })
    await flushPromises()
    expect(wrapper.text()).toContain('跨频道队列暂时不可用')
  })
})
