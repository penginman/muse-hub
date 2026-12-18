import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import RightDrawer from '@/components/layout/RightDrawer.vue'
import ChannelSchedulePane from '@/components/tasks/ChannelSchedulePane.vue'
import type { MuseNativeTaskOut } from '@/types/muse'

const { listScheduled } = vi.hoisted(() => ({ listScheduled: vi.fn() }))
vi.mock('@/api/scheduled-jobs', () => ({ scheduledJobApi: { list: listScheduled } }))

const nativeTask = {
  agent_id: 1, agent_handle: 'muse-1', job_id: 'job-1', title: '原生定时标题',
  schedule_key: 'daily', enabled: true, next_run_at_utc: null,
} as unknown as MuseNativeTaskOut

describe('RightDrawer 右栏精简', () => {
  beforeEach(() => {
    listScheduled.mockReset()
    listScheduled.mockResolvedValue({
      items: [
        { id: 1, enabled: true },
        { id: 2, enabled: true },
        { id: 3, enabled: false },
      ],
      total: 3, page: 1, page_size: 50,
    })
  })

  it('只显示五页签，定时角标只数本频道站内定时', async () => {
    const wrapper = mount(RightDrawer, {
      shallow: true,
      props: {
        open: true, activeTab: 'tasks', channelId: 7, tasks: [],
        museNativeTasks: [nativeTask], museNativeLoading: false,
        agents: [], channels: [], messages: [], contextBundle: null,
      },
    })
    await flushPromises()
    const tabLabels = wrapper.findAll('button').map((button) => button.text())
    for (const label of ['任务', '成员', '动态', '定时', '工作区']) {
      expect(tabLabels.some((text) => text.includes(label))).toBe(true)
    }
    for (const label of ['话题', '文件', '记忆']) {
      expect(tabLabels.some((text) => text.includes(label))).toBe(false)
    }
    expect(listScheduled).toHaveBeenCalledWith(7)
    const scheduleTab = wrapper.findAll('button').find((button) => button.text().includes('定时'))
    expect(scheduleTab!.text()).toContain('2')

    const workspaceTab = wrapper.findAll('button').find((button) => button.text().includes('工作区'))
    await workspaceTab!.trigger('click')
    expect(wrapper.emitted('changeTab')?.slice(-1)[0]).toEqual(['workspace'])
    wrapper.unmount()
  })

  it('频道定时面板不再显示原生定时', async () => {
    const wrapper = mount(ChannelSchedulePane, {
      shallow: true,
      props: {
        channelId: 7, agents: [], channels: [],
      },
    })
    await flushPromises()
    expect(wrapper.text()).not.toContain('原生定时标题')
    wrapper.unmount()
  })

  it('动态页签原生区块改为成员详情入口，点击跳转成员页签', async () => {
    const agent = {
      id: 1, handle: 'muse-63rw', display_name: '阿枢', transport: 'muse_direct',
      has_muse_cookie: true, status: 'idle',
    } as never
    const channel = {
      id: 7, name: '万神殿', members: [{ agent_id: 1, handle: 'muse-63rw', display_name: '阿枢', channel_role: 'supervisor' }],
    } as never
    const wrapper = mount(RightDrawer, {
      shallow: true,
      props: {
        open: true, activeTab: 'native', channelId: 7, tasks: [],
        museNativeTasks: [nativeTask], museNativeLoading: false,
        agents: [agent], channels: [channel], messages: [], contextBundle: null,
      },
    })
    await flushPromises()
    expect(wrapper.text()).toContain('原生目标与活动已移至成员详情')
    const chip = wrapper.findAll('button').find((button) => button.text().includes('阿枢'))
    await chip!.trigger('click')
    expect(wrapper.emitted('changeTab')?.slice(-1)[0]).toEqual(['members'])
    wrapper.unmount()
  })
})
