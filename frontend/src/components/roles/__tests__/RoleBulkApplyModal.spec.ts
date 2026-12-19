import { describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import RoleBulkApplyModal from '@/components/roles/RoleBulkApplyModal.vue'
import { rolePresetApi } from '@/api/role-presets'
import type { RolePreset } from '@/constants/rolePresets'
import type { AgentOut } from '@/types/muse'

vi.mock('@/api/role-presets', () => ({ rolePresetApi: { apply: vi.fn() } }))

const preset: RolePreset = {
  key: 'reviewer', label: '代码评审官', role: 'worker', defaultName: 'Reviewer',
  tagline: '专注发现回归问题', tags: ['review'], accent: '#123456', prompt: '审查改动。',
}
const agents = [
  { id: 1, display_name: '甲', handle: 'a', transport: 'muse_direct', has_muse_cookie: true },
  { id: 2, display_name: '乙', handle: 'b', transport: 'muse_direct', has_muse_cookie: true },
  { id: 3, display_name: '丙', handle: 'c', transport: 'hosted', has_muse_cookie: false },
] as unknown as AgentOut[]

describe('RoleBulkApplyModal', () => {
  it('仅列出直连 Muse，并把选中的目标提交给批量应用接口', async () => {
    const apply = vi.mocked(rolePresetApi.apply)
    apply.mockResolvedValue({ applied_agent_ids: [1, 2], count: 2 })
    const wrapper = mount(RoleBulkApplyModal, { props: { preset, agents }, global: { stubs: { teleport: true } } })

    expect(wrapper.text()).toContain('甲')
    expect(wrapper.text()).toContain('乙')
    expect(wrapper.text()).not.toContain('丙')
    const boxes = wrapper.findAll('input[type="checkbox"]')
    await boxes[0].setValue(true)
    await wrapper.find('form').trigger('submit')
    await flushPromises()

    expect(apply).toHaveBeenCalledWith({
      agent_ids: [1, 2], label: '代码评审官', role: 'worker', tagline: '专注发现回归问题', prompt: '审查改动。',
    })
    expect(wrapper.text()).toContain('2')
    wrapper.unmount()
  })
})
