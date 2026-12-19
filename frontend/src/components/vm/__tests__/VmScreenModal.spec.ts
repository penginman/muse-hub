import { describe, expect, it, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { ApiError } from '@/api/client'
import VmScreenModal from '@/components/vm/VmScreenModal.vue'

const start = vi.fn()
const wakeAgentVm = vi.fn()

vi.mock('@/api/vm-screen', () => ({
  vmScreenApi: { start: (...args: unknown[]) => start(...args), status: vi.fn() },
}))
vi.mock('@/api/realtimeSessions', () => ({
  wakeAgentVm: (...args: unknown[]) => wakeAgentVm(...args),
}))

function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>((res) => { resolve = res })
  return { promise, resolve }
}

const agent = (id: number) => ({
  id, handle: `agent-${id}`, display_name: `Agent ${id}`, transport: 'muse_direct', has_muse_cookie: true,
  status: 'idle', role: '', avatar: '', model: '', skills: [], connectors: [],
}) as never

describe('VmScreenModal 切换 Agent 期间的唤醒', () => {
  beforeEach(() => {
    start.mockReset()
    wakeAgentVm.mockReset()
    start.mockResolvedValue({ session_id: 's1', task_id: 't1', ws_url: '', expires_at: '' })
  })

  it('旧 Agent 的唤醒结果不会重连当前 Agent', async () => {
    const pending = deferred<{ awake: boolean; retryable: boolean }>()
    wakeAgentVm.mockReturnValue(pending.promise)
    const wrapper = mount(VmScreenModal, {
      props: { agent: agent(1), directAgents: [agent(1), agent(2)], ownerName: 'owner' },
      global: { stubs: { VmHeaderBar: true, VmMobileToolbar: true, VmSideChatPane: true } },
    })
    await flushPromises()
    start.mockClear()

    const vm = wrapper.vm as unknown as { wakeVm: () => Promise<void> }
    const waking = vm.wakeVm()
    await flushPromises()
    await wrapper.setProps({ agent: agent(2) })
    await flushPromises()

    pending.resolve({ awake: true, retryable: false })
    await waking
    await flushPromises()

    const calledIds = start.mock.calls.map((call) => call[0])
    expect(calledIds).toEqual([2])
  })

  it('连接 401 显示登录态失效并可触发重新登录', async () => {
    start.mockRejectedValue(new ApiError('登录已过期', 401))
    const wrapper = mount(VmScreenModal, {
      props: { agent: agent(1), directAgents: [agent(1)], ownerName: 'owner' },
      global: { stubs: { VmHeaderBar: true, VmMobileToolbar: true, VmSideChatPane: true } },
    })
    await flushPromises()
    await flushPromises()
    expect(wrapper.text()).toContain('Muse 账号登录态已失效')
    const relogin = wrapper.findAll('button').find((button) => button.text().includes('去更新登录态'))
    expect(relogin).toBeTruthy()
    await relogin!.trigger('click')
    expect(wrapper.emitted('relogin')).toHaveLength(1)
  })

  it('英文会话失效提示也识别为登录态失效并渲染重新登录按钮', async () => {
    start.mockRejectedValue(new ApiError('Muse session expired, please re-authenticate', 400))
    const wrapper = mount(VmScreenModal, {
      props: { agent: agent(1), directAgents: [agent(1)], ownerName: 'owner' },
      global: { stubs: { VmHeaderBar: true, VmMobileToolbar: true, VmSideChatPane: true } },
    })
    await flushPromises()
    await flushPromises()
    expect(wrapper.text()).toContain('Muse session expired, please re-authenticate')
    expect(wrapper.text()).toContain('Muse 账号登录态已失效')
    const relogin = wrapper.findAll('button').find((button) => button.text().includes('去更新登录态'))
    expect(relogin).toBeTruthy()
    await relogin!.trigger('click')
    expect(wrapper.emitted('relogin')).toHaveLength(1)
  })
})
