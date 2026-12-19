import { flushPromises, shallowMount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'
import OverviewView from '@/components/overview/OverviewView.vue'
import VmPreviewWall from '@/components/overview/VmPreviewWall.vue'
import type { AgentOut } from '@/types/muse'

const { getOverview } = vi.hoisted(() => ({ getOverview: vi.fn() }))
vi.mock('@/api/overview', () => ({ overviewApi: { get: getOverview } }))

const agent = {
  id: 3, handle: 'muse-2vmj', display_name: '星火', status: 'idle',
  current_step: null, quota_percent_used: 20, transport: 'muse_direct',
} as unknown as AgentOut

describe('OverviewView 接口权限样式组', () => {
  it('接口权限与活跃任务等同为卡片组，手机端经导航切换显隐', async () => {
    getOverview.mockResolvedValue({
      agents_summary: { online: 1, total: 1, working: 0, low_quota: 0 },
      quota_summary: { average_remaining_percent: 80, checked_count: 1, total_topup_balance: 0 },
      tasks_summary: { pending: 0, running: 0, waiting_human: 0 },
      pending_approvals_count: 0,
      active_tasks: [], upcoming_jobs: [], alerts: [],
    })
    const wrapper = shallowMount(OverviewView, { props: { agents: [agent], channels: [] } })
    await flushPromises()

    const section = wrapper.find('[data-testid="overview-api-access"]')
    expect(section.exists()).toBe(true)
    // Same card-group shell as fleet / active tasks / upcoming jobs.
    for (const cls of ['rounded-2xl', 'bg-white', 'border', 'border-[#EAEAEF]', 'overflow-hidden']) {
      expect(section.classes()).toContain(cls)
    }
    expect(section.text()).toContain('接口权限')
    // Hidden on mobile until its nav tab is chosen; always shown on lg.
    expect(section.classes()).toContain('hidden')
    expect(section.classes()).toContain('lg:block')

    const tab = wrapper.find('[data-testid="overview-mobile-tab-api"]')
    expect(tab.exists()).toBe(true)
    expect(tab.text()).toContain('接口权限')
    await tab.trigger('click')
    expect(wrapper.find('[data-testid="overview-api-access"]').classes()).not.toContain('hidden')

    // Global rules editor is another card group with its own mobile tab.
    const rules = wrapper.find('[data-testid="overview-global-rules"]')
    expect(rules.exists()).toBe(true)
    expect(rules.classes()).toContain('hidden')
    expect(rules.classes()).toContain('lg:block')
    const rulesTab = wrapper.find('[data-testid="overview-mobile-tab-rules"]')
    expect(rulesTab.text()).toContain('全局规则')
    await rulesTab.trigger('click')
    expect(wrapper.find('[data-testid="overview-global-rules"]').classes()).not.toContain('hidden')
    wrapper.unmount()
  })
})

describe('OverviewView VM 预览墙接线', () => {
  it('数据加载后渲染 VmPreviewWall 并把 takeover 转成 openVm', async () => {
    getOverview.mockResolvedValue({
      agents_summary: { online: 1, total: 1, working: 0, low_quota: 0 },
      quota_summary: { average_remaining_percent: 80, checked_count: 1, total_topup_balance: 0 },
      tasks_summary: { pending: 0, running: 0, waiting_human: 0 },
      pending_approvals_count: 0,
      active_tasks: [], upcoming_jobs: [], alerts: [],
    })
    const wrapper = shallowMount(OverviewView, { props: { agents: [agent], channels: [] } })
    await flushPromises()

    const wall = wrapper.findComponent(VmPreviewWall)
    expect(wall.exists()).toBe(true)
    expect(wall.props('agents')).toEqual([agent])

    wall.vm.$emit('takeover', { agent_id: agent.id })
    expect(wrapper.emitted('openVm')).toEqual([[agent]])
    wrapper.unmount()
  })
})

describe('OverviewView waiting_human 文案区分', () => {
  it('活跃任务显示待审查，智能体真审批仍显示待审批', async () => {
    getOverview.mockResolvedValue({
      agents_summary: { online: 1, total: 1, working: 0, low_quota: 0 },
      quota_summary: { average_remaining_percent: 80, checked_count: 1, total_topup_balance: 0 },
      tasks_summary: { pending: 0, running: 0, waiting_human: 1 },
      pending_approvals_count: 1,
      active_tasks: [{ id: 29, channel_id: 1, channel_name: 'general', title: '小项前端', status: 'waiting_human', priority: 'normal', progress: 100, assignee_agent_id: 3, assignee_handle: 'muse-2vmj', current_step: null, updated_at: new Date().toISOString() }],
      upcoming_jobs: [], alerts: [],
    })
    const waitingAgent = { ...agent, status: 'waiting_human' } as unknown as AgentOut
    const wrapper = shallowMount(OverviewView, { props: { agents: [waitingAgent], channels: [] } })
    await flushPromises()
    expect(wrapper.text()).toContain('待审查')
    expect(wrapper.text()).toContain('待审批')
    wrapper.unmount()
  })
})
