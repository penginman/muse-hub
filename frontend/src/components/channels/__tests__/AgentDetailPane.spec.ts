import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import AgentDetailPane from '@/components/channels/AgentDetailPane.vue'
import ChannelMembersPane from '@/components/channels/ChannelMembersPane.vue'
import type { AgentOut, ChannelOut, MuseNativeTaskOut } from '@/types/muse'

const { activity, goals } = vi.hoisted(() => ({ activity: vi.fn(), goals: vi.fn() }))
vi.mock('@/api/nativeOps', () => ({
  nativeOpsApi: { activity, goals, deleteGoal: vi.fn(), resetSideChat: vi.fn() },
}))

const agent = (id: number, displayName: string, native = true) => ({
  id, handle: `muse-${id}`, display_name: displayName, role: 'dev',
  transport: native ? 'muse_direct' : 'bridge', has_muse_cookie: native,
  status: 'idle', current_step: null,
}) as AgentOut

const nativeTask = (agentId: number, title: string) => ({
  agent_id: agentId, agent_handle: `muse-${agentId}`, agent_name: title,
  job_id: `job-${agentId}`, title, schedule_key: 'daily', mode: 'cron',
  enabled: true, next_run_at_utc: null, timezone: 'Asia/Shanghai', pausable: true,
}) as MuseNativeTaskOut

describe('AgentDetailPane 智能体详情', () => {
  beforeEach(() => {
    activity.mockReset()
    goals.mockReset()
    activity.mockResolvedValue({
      activity: [{ id: 'a1', title: '完成了巡检', summary: '', status: 'done', timestamp: null, goal_id: null }],
      subagents: { items: [] },
    })
    goals.mockResolvedValue([
      { id: 'g1', title: '长期跟进目标', subtitle: '', status: 'active', schedule: '每天', updated_at: null },
    ])
  })

  it('只显示该智能体的原生定时、目标与活动，操作与返回可用', async () => {
    const wrapper = mount(AgentDetailPane, {
      props: {
        agent: agent(1, '阿枢'), agents: [agent(1, '阿枢'), agent(2, '星火')],
        channelId: 7, channelRole: 'supervisor',
        museNativeTasks: [nativeTask(1, '阿枢的原生定时'), nativeTask(2, '星火的原生定时')],
        museNativeLoading: false,
      },
    })
    await flushPromises()
    expect(wrapper.text()).toContain('阿枢')
    expect(wrapper.text()).toContain('主管')
    expect(wrapper.text()).toContain('Meta 原生定时')
    expect(wrapper.text()).toContain('阿枢的原生定时')
    expect(wrapper.text()).not.toContain('星火的原生定时')
    expect(wrapper.text()).toContain('长期跟进目标')
    expect(wrapper.text()).toContain('完成了巡检')
    expect(activity).toHaveBeenCalledWith(1, 30)
    expect(goals).toHaveBeenCalledWith(1)

    const pause = wrapper.findAll('button').find((button) => button.text().trim() === '暂停')
    await pause!.trigger('click')
    expect(wrapper.emitted('controlMuseTask')?.[0]).toEqual([{ agentId: 1, jobId: 'job-1', action: 'pause' }])

    const back = wrapper.findAll('button').find((button) => button.text().includes('返回成员'))
    await back!.trigger('click')
    expect(wrapper.emitted('back')).toHaveLength(1)
    wrapper.unmount()
  })

  it('非直连智能体显示无原生数据提示', async () => {
    const wrapper = mount(AgentDetailPane, {
      props: {
        agent: agent(3, '外部成员', false), agents: [agent(3, '外部成员', false)],
        channelId: 7, museNativeTasks: [], museNativeLoading: false,
      },
    })
    await flushPromises()
    expect(wrapper.text()).toContain('暂无 Meta 原生数据')
    expect(activity).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('成员列表点开智能体发出 openAgent', async () => {
    const channel = {
      id: 7, default_agent_id: 1,
      members: [{ agent_id: 1, handle: 'muse-1', display_name: '阿枢', auto_reply: true, channel_role: 'supervisor' }],
    } as unknown as ChannelOut
    const wrapper = mount(ChannelMembersPane, { props: { channel } })
    const button = wrapper.findAll('button').find((item) => item.text().includes('阿枢'))
    await button!.trigger('click')
    expect(wrapper.emitted('openAgent')?.[0]).toEqual([1])
    wrapper.unmount()
  })
})
