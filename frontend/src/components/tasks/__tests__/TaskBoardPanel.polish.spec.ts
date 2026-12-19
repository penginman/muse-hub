import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, shallowMount } from '@vue/test-utils'
import TaskBoardPanel from '@/components/tasks/TaskBoardPanel.vue'
import { taskApi } from '@/api/tasks'
import type { AgentOut, TaskOut } from '@/types/muse'

vi.mock('@/api/tasks', () => ({ taskApi: { detail: vi.fn(), review: vi.fn(), requeue: vi.fn() } }))

function makeAgent(id: number, handle: string, status = 'idle'): AgentOut {
  return { id, handle, display_name: handle, role: 'worker', transport: 'external_mcp', status, progress: 0, current_step: '' } as unknown as AgentOut
}
function makeTask(over: Record<string, unknown> = {}): TaskOut {
  return { id: 1, channel_id: 1, title: '任务', instruction: '', priority: 'normal', status: 'pending', progress: 0, assignee_agent_id: 1, review_mode: 'auto', ...over } as unknown as TaskOut
}
function runs() {
  return [
    { id: 201, agent_id: 1, status: 'running', steps: [{ id: 1, step_no: 1, kind: 'tool', detail: { current_step: '跑工具' } }] },
    { id: 202, agent_id: 2, status: 'queued', steps: [] },
  ]
}

describe('TaskBoardPanel polish', () => {
  beforeEach(() => {
    vi.mocked(taskApi.detail).mockReset()
    vi.mocked(taskApi.requeue).mockReset()
    vi.mocked(taskApi.review).mockReset()
  })

  it('renders Chinese priority labels for all values', () => {
    const tasks = [makeTask({ id: 1, priority: 'urgent' }), makeTask({ id: 2, priority: 'high' }), makeTask({ id: 3, priority: 'normal' }), makeTask({ id: 4, priority: 'low' })]
    const wrapper = shallowMount(TaskBoardPanel, { props: { tasks, agents: [] } })
    expect(wrapper.text()).toContain('紧急')
    expect(wrapper.text()).toContain('高')
    expect(wrapper.text()).toContain('普通')
    expect(wrapper.text()).toContain('低')
    expect(wrapper.text()).not.toContain('urgent')
  })

  it('waiting_human 任务显示待审查，人工验收仍显示待验收，不混真审批', () => {
    const auto = shallowMount(TaskBoardPanel, { props: { tasks: [makeTask({ id: 1, status: 'waiting_human', review_mode: 'auto' })], agents: [] } })
    expect(auto.text()).toContain('待审查')
    expect(auto.text()).not.toContain('待审批')
    expect(auto.text()).not.toContain('待验收')
    const human = shallowMount(TaskBoardPanel, { props: { tasks: [makeTask({ id: 2, status: 'waiting_human', review_mode: 'human' })], agents: [] } })
    expect(human.text()).toContain('待验收')
    expect(human.text()).not.toContain('待审批')
  })

  it('shows handles and Chinese run/step statuses when expanded', async () => {
    vi.mocked(taskApi.detail).mockResolvedValue({ ...makeTask(), agent_runs: runs() } as never)
    const wrapper = shallowMount(TaskBoardPanel, { props: { tasks: [makeTask()], agents: [makeAgent(1, 'alice'), makeAgent(2, 'bob')] } })
    await wrapper.find('.cursor-pointer').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('Run #201 · @alice（执行中）')
    expect(wrapper.text()).toContain('Run #202 · @bob（排队中）')
    expect(wrapper.text()).toContain('工具调用')
  })

  it('sorts assignees, disables unavailable choices and resets the select', async () => {
    const agents = [makeAgent(1, 'alice'), makeAgent(5, 'bob'), makeAgent(3, 'old', 'offline'), makeAgent(4, 'expired', 'auth_expired'), makeAgent(2, 'pending', 'pending_handshake')]
    vi.mocked(taskApi.detail).mockResolvedValue(makeTask())
    const wrapper = shallowMount(TaskBoardPanel, { props: { tasks: [makeTask()], agents } })
    await wrapper.find('.cursor-pointer').trigger('click')
    await flushPromises()
    const select = wrapper.find('select')
    const options = select.findAll('option')
    const byText = (text: string) => options.find((option) => option.text().includes(text))!
    expect(byText('@alice').attributes('disabled')).toBeDefined()
    expect(byText('@bob').attributes('disabled')).toBeUndefined()
    expect(byText('@old').attributes('disabled')).toBeDefined()
    expect(byText('@expired').attributes('disabled')).toBeDefined()
    expect(byText('@pending').attributes('disabled')).toBeDefined()
    expect(options[1].text()).toContain('@alice')
    await select.setValue('5')
    expect(wrapper.emitted('reassignTask')).toEqual([[{ taskId: 1, agentId: 5 }]])
    expect((select.element as HTMLSelectElement).value).toBe('')
  })

  it('展开任务后 props.tasks 状态或进度变化会重新拉取详情', async () => {
    vi.mocked(taskApi.detail).mockResolvedValue(makeTask({ id: 1, status: 'running', progress: 10 }))
    const wrapper = shallowMount(TaskBoardPanel, { props: { tasks: [makeTask({ id: 1, status: 'running', progress: 10, updated_at: 't1' })], agents: [makeAgent(1, 'alice')] } })
    await wrapper.find('.cursor-pointer').trigger('click')
    await flushPromises()
    expect(taskApi.detail).toHaveBeenCalledTimes(1)
    await wrapper.setProps({ tasks: [makeTask({ id: 1, status: 'running', progress: 60, updated_at: 't2' })] })
    await flushPromises()
    expect(taskApi.detail).toHaveBeenCalledTimes(2)
  })

  it('重新派发成功后通知外层刷新 taskChanged', async () => {
    vi.mocked(taskApi.requeue).mockResolvedValue(makeTask({ id: 9, status: 'pending' }))
    vi.mocked(taskApi.detail).mockResolvedValue(makeTask({ id: 9, status: 'pending' }))
    const wrapper = shallowMount(TaskBoardPanel, { props: { tasks: [makeTask({ id: 9, status: 'failed' })], agents: [makeAgent(1, 'alice')] } })
    const header = wrapper.findAll('button').find((button) => button.text().includes('已结束任务'))
    await header!.trigger('click')
    const requeue = wrapper.findAll('button').find((button) => button.text().includes('重新派发'))
    await requeue!.trigger('click')
    await flushPromises()
    expect(taskApi.requeue).toHaveBeenCalledWith(9, {})
    expect(wrapper.emitted('taskChanged')).toHaveLength(1)
  })
})
