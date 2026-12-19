import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import AgentApiAccessPanel from '@/components/channels/AgentApiAccessPanel.vue'
import { normalizeAgentApiAccess } from '@/api/agentApiAccess'

const { get, setPermission, revoke, rotate } = vi.hoisted(() => ({
  get: vi.fn(), setPermission: vi.fn(), revoke: vi.fn(), rotate: vi.fn(),
}))
vi.mock('@/api/agentApiAccess', async (importOriginal) => {
  const original = await importOriginal<typeof import('@/api/agentApiAccess')>()
  return { ...original, agentApiAccessApi: { get, setPermission, revoke, rotate } }
})

const access = {
  exists: true,
  tokenHashMasked: 'sha256:ab12…9f3c',
  permissions: [
    { key: 'tickets.create', label: '创建任务单', enabled: true },
    { key: 'avatar.upload', label: '上传头像', enabled: false },
  ],
  lastUsedAt: '2026-12-18T15:00:00Z',
  tokenCreatedAt: '2026-12-18T14:00:00Z',
  revoked: false,
}

describe('AgentApiAccessPanel 接口权限面板', () => {
  beforeEach(() => {
    get.mockReset(); setPermission.mockReset(); revoke.mockReset(); rotate.mockReset()
    get.mockResolvedValue(structuredClone(access))
  })

  it('normalize 容错权限数组与对象两种形态', () => {
    const fromArray = normalizeAgentApiAccess({
      token_hash_masked: 'sha256:ab…cd',
      permissions: [{ key: 'tickets.read', enabled: true }],
      last_used_at: null,
    })
    expect(fromArray.tokenHashMasked).toBe('sha256:ab…cd')
    expect(fromArray.permissions[0]).toEqual({ key: 'tickets.read', label: '查看任务单', enabled: true })
    const fromMap = normalizeAgentApiAccess({ permissions: { 'avatar.upload': false, 'rules.write': true } })
    expect(fromMap.permissions[0].enabled).toBe(false)
    expect(fromMap.permissions[1]).toEqual({ key: 'rules.write', label: '改全局规则', enabled: true })
    expect(fromMap.tokenHashMasked).toBeNull()
    expect(fromArray.exists).toBe(true)
    expect(normalizeAgentApiAccess({ exists: false, permissions: {} }).exists).toBe(false)
  })

  it('显示哈希掩码、最近使用与权限开关，切换调用接口', async () => {
    setPermission.mockResolvedValue(structuredClone(access))
    const wrapper = mount(AgentApiAccessPanel, { props: { agentId: 3 } })
    await flushPromises()
    expect(wrapper.find('[data-testid="token-hash-masked"]').text()).toContain('ab12')
    expect(wrapper.text()).toContain('创建任务单')
    const toggle = wrapper.find('[data-testid="permission-avatar.upload"]')
    expect(toggle.attributes('aria-checked')).toBe('false')
    await toggle.trigger('click')
    await flushPromises()
    expect(setPermission).toHaveBeenCalledWith(3, 'avatar.upload', true)
    wrapper.unmount()
  })

  it('切换失败回滚开关状态', async () => {
    setPermission.mockRejectedValue(new Error('boom'))
    const wrapper = mount(AgentApiAccessPanel, { props: { agentId: 3 } })
    await flushPromises()
    const toggle = wrapper.find('[data-testid="permission-tickets.create"]')
    await toggle.trigger('click')
    await flushPromises()
    expect(toggle.attributes('aria-checked')).toBe('true')
    expect(wrapper.emitted('toast')).toBeTruthy()
    wrapper.unmount()
  })

  it('轮换与吊销调用接口并刷新面板', async () => {
    rotate.mockResolvedValue({ ...structuredClone(access), tokenHashMasked: 'sha256:zz99…1111' })
    revoke.mockResolvedValue({ ...structuredClone(access), revoked: true })
    const wrapper = mount(AgentApiAccessPanel, { props: { agentId: 3 } })
    await flushPromises()
    await wrapper.find('[data-testid="api-access-rotate"]').trigger('click')
    await flushPromises()
    expect(rotate).not.toHaveBeenCalled()
    await wrapper.find('[data-testid="api-access-rotate"]').trigger('click')
    await flushPromises()
    expect(rotate).toHaveBeenCalledWith(3)
    expect(wrapper.find('[data-testid="token-hash-masked"]').text()).toContain('zz99')
    await wrapper.find('[data-testid="api-access-revoke"]').trigger('click')
    await flushPromises()
    expect(revoke).not.toHaveBeenCalled()
    await wrapper.find('[data-testid="api-access-cancel"]').trigger('click')
    await wrapper.find('[data-testid="api-access-revoke"]').trigger('click')
    await wrapper.find('[data-testid="api-access-revoke"]').trigger('click')
    await flushPromises()
    expect(revoke).toHaveBeenCalledWith(3)
    expect(wrapper.text()).toContain('已吊销')
    wrapper.unmount()
  })

  it('未创建令牌时显示未创建态，开关与吊销禁用，按钮为生成令牌', async () => {
    get.mockResolvedValue({
      ...structuredClone(access), exists: false, tokenHashMasked: null, lastUsedAt: null,
    })
    rotate.mockResolvedValue(structuredClone(access))
    const wrapper = mount(AgentApiAccessPanel, { props: { agentId: 3 } })
    await flushPromises()
    expect(wrapper.find('[data-testid="api-access-not-created"]').text()).toContain('未创建令牌')
    expect(wrapper.find('[data-testid="permission-tickets.create"]').attributes('disabled')).toBeDefined()
    expect(wrapper.find('[data-testid="api-access-revoke"]').attributes('disabled')).toBeDefined()
    const rotateButton = wrapper.find('[data-testid="api-access-rotate"]')
    expect(rotateButton.text()).toContain('生成令牌')
    await rotateButton.trigger('click')
    await rotateButton.trigger('click')
    await flushPromises()
    expect(rotate).toHaveBeenCalledWith(3)
    expect(wrapper.find('[data-testid="api-access-not-created"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('总览卡片头部显示智能体名与 handle，一屏区分四人', async () => {
    const wrapper = mount(AgentApiAccessPanel, {
      props: { agentId: 3, agentName: '星火', agentHandle: 'muse-2vmj' },
    })
    await flushPromises()
    expect(wrapper.text()).toContain('星火')
    expect(wrapper.text()).toContain('@muse-2vmj')
    wrapper.unmount()
  })

  it('embedded 时去掉自带卡片壳，融入总览样式组', async () => {
    const wrapper = mount(AgentApiAccessPanel, { props: { agentId: 3, embedded: true } })
    await flushPromises()
    const root = wrapper.find('[data-testid="agent-api-access-panel"]')
    expect(root.classes()).toContain('p-4')
    expect(root.classes()).not.toContain('rounded-xl')
    expect(root.classes()).not.toContain('border')
    wrapper.unmount()
  })
})
