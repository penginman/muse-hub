import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import GlobalRulesEditor from '@/components/overview/GlobalRulesEditor.vue'
import { ApiError } from '@/api/client'

const { getGlobal, saveGlobal } = vi.hoisted(() => ({ getGlobal: vi.fn(), saveGlobal: vi.fn() }))
vi.mock('@/api/rules', () => ({ rulesApi: { getGlobal, saveGlobal } }))

const loaded = { content: '旧规则', updatedAt: '2026-12-19T02:00:00Z', updatedBy: 'admin', version: 1 }

describe('GlobalRulesEditor 全局规则编辑', () => {
  beforeEach(() => {
    getGlobal.mockReset()
    saveGlobal.mockReset()
  })

  it('加载后可编辑保存，保存成功更新基线并提示', async () => {
    getGlobal.mockResolvedValue(loaded)
    saveGlobal.mockResolvedValue({ ...loaded, content: '新规则', version: 2 })
    const wrapper = mount(GlobalRulesEditor)
    await flushPromises()

    const textarea = wrapper.get('[data-testid="global-rules-textarea"]')
    expect((textarea.element as HTMLTextAreaElement).value).toBe('旧规则')
    expect(wrapper.get('[data-testid="global-rules-save"]').attributes('disabled')).toBeDefined()

    await textarea.setValue('新规则')
    expect(wrapper.text()).toContain('有未保存修改')
    await wrapper.get('[data-testid="global-rules-save"]').trigger('click')
    await flushPromises()

    expect(saveGlobal).toHaveBeenCalledWith('新规则', 1)
    expect(wrapper.text()).toContain('已保存')
    expect(wrapper.emitted('toast')).toEqual([[{ text: '全局规则已保存', tone: 'success' }]])
    wrapper.unmount()
  })

  it('保存失败保留草稿与未保存状态，不假装已保存', async () => {
    getGlobal.mockResolvedValue(loaded)
    saveGlobal.mockRejectedValue(new Error('offline'))
    const wrapper = mount(GlobalRulesEditor)
    await flushPromises()

    const textarea = wrapper.get('[data-testid="global-rules-textarea"]')
    await textarea.setValue('没存上的规则')
    await wrapper.get('[data-testid="global-rules-save"]').trigger('click')
    await flushPromises()

    expect((textarea.element as HTMLTextAreaElement).value).toBe('没存上的规则')
    expect(wrapper.text()).toContain('有未保存修改')
    expect(wrapper.emitted('toast')).toEqual([
      [{ text: '全局规则保存失败，草稿已保留', tone: 'error' }],
    ])
    wrapper.unmount()
  })

  it('放弃修改恢复已保存内容；加载失败可重试', async () => {
    getGlobal.mockRejectedValueOnce(new Error('down')).mockResolvedValueOnce(loaded)
    const wrapper = mount(GlobalRulesEditor)
    await flushPromises()
    expect(wrapper.text()).toContain('全局规则加载失败')

    const retry = wrapper.findAll('button').find((button) => button.text().includes('重试'))
    await retry!.trigger('click')
    await flushPromises()

    const textarea = wrapper.get('[data-testid="global-rules-textarea"]')
    await textarea.setValue('临时改动')
    await wrapper.get('[data-testid="global-rules-discard"]').trigger('click')
    expect((textarea.element as HTMLTextAreaElement).value).toBe('旧规则')
    wrapper.unmount()
  })

  it('409 版本冲突：提示刷新、草稿保留、不假装已保存', async () => {
    getGlobal.mockResolvedValue(loaded)
    saveGlobal.mockRejectedValue(new ApiError('version conflict', 409))
    const wrapper = mount(GlobalRulesEditor)
    await flushPromises()
    const textarea = wrapper.get('[data-testid="global-rules-textarea"]')
    await textarea.setValue('我的改动')
    await wrapper.get('[data-testid="global-rules-save"]').trigger('click')
    await flushPromises()
    expect((textarea.element as HTMLTextAreaElement).value).toBe('我的改动')
    expect(wrapper.text()).toContain('有未保存修改')
    expect(wrapper.emitted('toast')).toEqual([
      [{ text: '规则已被他人更新，草稿已保留；请刷新后重新应用修改', tone: 'error' }],
    ])
    wrapper.unmount()
  })
})
