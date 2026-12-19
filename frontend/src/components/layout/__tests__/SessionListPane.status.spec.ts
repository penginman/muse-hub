import { describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import SessionListPane from '@/components/layout/SessionListPane.vue'

vi.mock('@/api/voiceAvatarDiag', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/api/voiceAvatarDiag')>()
  return { ...actual, nativeProfile: vi.fn().mockResolvedValue({ avatar: { assets: [] } }) }
})

describe('SessionListPane status copy', () => {
  it('uses 握手 copy and Chinese status labels instead of raw status codes', async () => {
    const pending = { id: 1, handle: 'pending', display_name: '待握手成员', role: 'worker', transport: 'external_mcp', status: 'pending_handshake', current_step: '', progress: 0 } as never
    const working = { id: 2, handle: 'busy', display_name: '执行成员', role: 'worker', transport: 'external_mcp', status: 'working', current_step: '', progress: 0 } as never
    const wrapper = mount(SessionListPane, {
      props: {
        channels: [], agents: [pending, working], activeChannelId: null,
        unreadByChannel: {}, lastPreviewByChannel: {}, onlineCount: 0,
      },
    })
    await flushPromises()
    const text = wrapper.text()
    expect(text).toContain('待握手')
    expect(text).toContain('等待握手报到')
    expect(text).toContain('执行中')
    expect(text).not.toContain('待交手')
    expect(text).not.toContain('等待交手')
    expect(text).not.toContain('working')
  })

  it('搜索框支持一键清空，空搜索时不显示清空按钮', async () => {
    const group = { id: 1, slug: 'general', name: '综合频道', topic: '', channel_type: 'group', dm_agent_id: null, is_muted: false, max_hops: 6, created_at: '2026-01-01T00:00:00Z', members: [] } as never
    const wrapper = mount(SessionListPane, {
      props: { channels: [group], agents: [], activeChannelId: null, unreadByChannel: {}, lastPreviewByChannel: {}, onlineCount: 0 },
    })
    const input = wrapper.find('input[type="text"]')
    await input.setValue('不存在的关键词')
    expect(wrapper.text()).toContain('未找到匹配的群聊或成员')
    expect(wrapper.find('[aria-label="清空搜索"]').exists()).toBe(true)
    await wrapper.find('[aria-label="清空搜索"]').trigger('click')
    expect((input.element as HTMLInputElement).value).toBe('')
    expect(wrapper.find('[aria-label="清空搜索"]').exists()).toBe(false)
    expect(wrapper.text()).toContain('综合频道')
  })

  it('仅未读且无未读会话时显示空态提示，点击显示全部恢复列表', async () => {
    const idle = { id: 2, handle: 'idle', display_name: '空闲成员', role: 'worker', transport: 'external_mcp', status: 'idle', current_step: '', progress: 0 } as never
    const wrapper = mount(SessionListPane, {
      props: { channels: [], agents: [idle], activeChannelId: null, unreadByChannel: {}, lastPreviewByChannel: {}, onlineCount: 1 },
    })
    const unreadButton = wrapper.findAll('button').find((button) => button.text() === '未读')
    await unreadButton!.trigger('click')
    expect(wrapper.text()).toContain('暂无未读会话')
    const reset = wrapper.findAll('button').find((button) => button.text() === '显示全部')
    expect(reset).toBeTruthy()
    await reset!.trigger('click')
    expect(wrapper.text()).not.toContain('暂无未读会话')
    expect(wrapper.text()).toContain('空闲成员')
  })
})
