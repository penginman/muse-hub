import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import TaskTicketPanel from '@/components/tasks/TaskTicketPanel.vue'
import { archivedTickets, groupTickets, normalizeTicketList } from '@/utils/taskTickets'
import type { AgentOut } from '@/types/muse'

const { list, create, detail, cancel, close, reject } = vi.hoisted(() => ({
  list: vi.fn(), create: vi.fn(), detail: vi.fn(), cancel: vi.fn(), close: vi.fn(), reject: vi.fn(),
}))
vi.mock('@/api/taskTickets', () => ({ taskTicketApi: { list, create, detail, cancel, close, reject } }))

const agents = [
  { id: 1, handle: 'muse-63rw', display_name: '阿枢' },
  { id: 2, handle: 'muse-2vmj', display_name: '星火' },
] as AgentOut[]

const payload = {
  items: [
    { id: 3, channel_id: 7, title: '待办单', detail: '细节', assignee_agent_id: 2, status: 'todo', updated_at: '2026-12-18T05:00:00Z' },
    { id: 1, channel_id: 7, title: '进行单', detail: '做事', assignee_handle: 'muse-2vmj', status: 'running', source_message_id: 42, updated_at: '2026-12-18T06:00:00Z' },
    { id: 2, channel_id: 7, title: '审查单', detail: '交活', result: '做完了', assignee_agent_id: 2, status: 'waiting_human', updated_at: '2026-12-18T06:30:00Z' },
    { id: 4, channel_id: 7, title: '完成单', result_summary: '旧字段结果', assignee_agent_id: 1, status: 'done', updated_at: '2026-12-18T04:00:00Z' },
    { id: 5, channel_id: 7, title: '取消单', assignee_agent_id: 1, status: 'cancelled', updated_at: '2026-12-18T03:00:00Z' },
  ],
}

describe('taskTickets adapter', () => {
  it('归一化新旧字段与状态别名，分组进行中/待审查在前，完成取消归档', () => {
    const tickets = normalizeTicketList(payload)
    expect(tickets.find((t) => t.id === 1)?.status).toBe('in_progress')
    expect(tickets.find((t) => t.id === 2)?.status).toBe('in_review')
    expect(tickets.find((t) => t.id === 4)?.result).toBe('旧字段结果')
    expect(groupTickets(tickets).map((g) => g.status)).toEqual(['in_progress', 'in_review', 'todo'])
    expect(archivedTickets(tickets).map((t) => t.id)).toEqual([4, 5])
  })
})

describe('TaskTicketPanel', () => {
  beforeEach(() => {
    list.mockReset(); create.mockReset(); detail.mockReset(); cancel.mockReset(); close.mockReset(); reject.mockReset()
    list.mockResolvedValue(payload)
    detail.mockRejectedValue(new Error('no detail'))
  })

  it('小卡片只显标题负责人状态更新时间，点击展开详情与关联消息，归档默认收起', async () => {
    const wrapper = mount(TaskTicketPanel, { props: { channelId: 7, agents } })
    await flushPromises()
    const text = wrapper.text()
    expect(text).toContain('进行单')
    expect(text).toContain('星火')
    expect(text).toContain('进行中')
    expect(text).not.toContain('完成单')
    expect(text).toContain('已归档 (2)')

    const card = wrapper.findAll('button').find((b) => b.text().includes('进行单'))
    await card!.trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('做事')
    const jump = wrapper.findAll('button').find((b) => b.text().includes('关联消息'))
    await jump!.trigger('click')
    expect(wrapper.emitted('jumpMessage')).toEqual([[42]])

    const archiveToggle = wrapper.findAll('button').find((b) => b.text().includes('已归档'))
    await archiveToggle!.trigger('click')
    expect(wrapper.text()).toContain('完成单')
    wrapper.unmount()
  })

  it('refreshKey 变化（ticket.updated）防抖重拉列表', async () => {
    vi.useFakeTimers()
    try {
      const wrapper = mount(TaskTicketPanel, { props: { channelId: 7, agents, refreshKey: 0 } })
      await vi.waitFor(() => expect(list).toHaveBeenCalledTimes(1))
      await wrapper.setProps({ refreshKey: 1 })
      await wrapper.setProps({ refreshKey: 2 })
      expect(list).toHaveBeenCalledTimes(1)
      await vi.advanceTimersByTimeAsync(350)
      expect(list).toHaveBeenCalledTimes(2)
      wrapper.unmount()
    } finally {
      vi.useRealTimers()
    }
  })

  it('轻量建单三项提交新接口', async () => {
    create.mockResolvedValue({ id: 9 })
    const wrapper = mount(TaskTicketPanel, { props: { channelId: 7, agents } })
    await flushPromises()
    await wrapper.findAll('button').find((b) => b.text().includes('新建任务单'))!.trigger('click')
    await wrapper.find('input').setValue('新单子')
    await wrapper.find('select').setValue('2')
    await wrapper.find('textarea').setValue('详情内容')
    await wrapper.find('form').trigger('submit')
    await flushPromises()
    expect(create).toHaveBeenCalledWith(7, { title: '新单子', assignee_agent_id: 2, detail: '详情内容' })
    wrapper.unmount()
  })

  it('待审查单可通过关单', async () => {
    close.mockResolvedValue({})
    const wrapper = mount(TaskTicketPanel, { props: { channelId: 7, agents } })
    await flushPromises()
    await wrapper.findAll('button').find((b) => b.text().includes('审查单'))!.trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('做完了')
    await wrapper.findAll('button').find((b) => b.text().includes('通过关单'))!.trigger('click')
    await flushPromises()
    expect(close).toHaveBeenCalledWith(7, 2, '')
    wrapper.unmount()
  })
})
