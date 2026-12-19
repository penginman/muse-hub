import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import RoleGalleryView from '@/components/roles/RoleGalleryView.vue'
import { readRoleFilters, roleCategoryLabel, writeRoleFilters } from '@/components/roles/roleFilterStore'
import { getRolePresets } from '@/constants/rolePresets'
import { setLocale } from '@/i18n'
import { agentApi } from '@/api/agents'
import { workspaceApi } from '@/api/workspace'

vi.mock('@/api/role-presets', () => ({
  rolePresetApi: {
    list: vi.fn().mockResolvedValue({ items: [], total: 0, page: 1, page_size: 50 }),
    create: vi.fn(),
    remove: vi.fn(),
  },
}))
vi.mock('@/api/agents', () => ({ agentApi: { update: vi.fn() } }))
vi.mock('@/api/workspace', () => ({ workspaceApi: { burnPersona: vi.fn() } }))

describe('角色筛选保活', () => {
  beforeEach(() => {
    sessionStorage.clear()
    vi.clearAllMocks()
  })
  afterEach(() => setLocale('zh-CN'))

  it('筛选状态写入 sessionStorage 并可原样读回', () => {
    writeRoleFilters({ query: '审查', role: 'auditor', tag: '安全' })
    expect(readRoleFilters()).toEqual({ query: '审查', role: 'auditor', tag: '安全' })
  })

  it('损坏的存储回退为空筛选，不抛错', () => {
    sessionStorage.setItem('muse:role-gallery-filters', '{not-json')
    expect(readRoleFilters()).toEqual({ query: '', role: '', tag: '' })
    expect(roleCategoryLabel('developer')).toBe('研发')
    expect(roleCategoryLabel('unknown-role')).toBe('unknown-role')
  })

  it('重新挂载 RoleGalleryView 后恢复上次关键词筛选', async () => {
    sessionStorage.setItem('muse:role-gallery-filters', JSON.stringify({ query: '不存在的关键词zzz', role: 'developer', tag: '' }))
    const wrapper = mount(RoleGalleryView, { props: { agents: [] } })
    await flushPromises()
    const input = wrapper.find('input[type="search"]')
    expect((input.element as HTMLInputElement).value).toBe('不存在的关键词zzz')
    expect(wrapper.text()).toContain('没有匹配的角色卡')
    wrapper.unmount()
  })

  it('切换语言后角色卡与分类标签立即更新', async () => {
    setLocale('en-US')
    expect(getRolePresets().find((p) => p.key === 'lead')?.label).toBe('Tech Lead')
    expect(roleCategoryLabel('developer')).toBe('Development')

    const wrapper = mount(RoleGalleryView, { props: { agents: [] } })
    await flushPromises()
    expect(wrapper.text()).toContain('Tech Lead')

    setLocale('zh-CN')
    expect(getRolePresets().find((p) => p.key === 'lead')?.label).toBe('技术负责人')
    expect(roleCategoryLabel('developer')).toBe('研发')
    await flushPromises()
    expect(wrapper.text()).toContain('技术负责人')
    expect(wrapper.text()).not.toContain('Tech Lead')
    wrapper.unmount()
  })

  it('烧录人格时传 write_team_rules: true（fork 保留写团队守则）', async () => {
    vi.mocked(agentApi.update).mockResolvedValue({} as never)
    vi.mocked(workspaceApi.burnPersona).mockResolvedValue({ agent_id: 7, written_files: [], persona_synced_at: '' })
    const agent = { id: 7, handle: 'muse-2vmj', display_name: '星火', transport: 'muse_direct' }
    const wrapper = mount(RoleGalleryView, { props: { agents: [agent] as never } })
    await flushPromises()
    await wrapper.find('button[aria-label="烧录设置"]').trigger('click')
    await wrapper.find('input[type="checkbox"]').setValue(true)
    await wrapper.find('[data-testid="apply-preset"]').trigger('click')
    await flushPromises()
    expect(workspaceApi.burnPersona).toHaveBeenCalledWith(7, expect.objectContaining({ write_team_rules: true }))
    wrapper.unmount()
  })
})
