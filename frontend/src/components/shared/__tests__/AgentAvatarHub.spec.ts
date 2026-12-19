import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import AgentAvatar from '@/components/shared/AgentAvatar.vue'
import AgentDetailPane from '@/components/channels/AgentDetailPane.vue'
import AgentCard from '@/components/agents/AgentCard.vue'
import { extractHubAvatarUrl } from '@/api/agentAvatar'
import type { AgentOut } from '@/types/muse'

const { loadAgentAvatar, loadHubAvatarUrl, loadAvatarThumbnail, loadAvatarVideo, uploadHubAvatar, resetHubAvatar } = vi.hoisted(() => ({
  loadAgentAvatar: vi.fn(),
  loadHubAvatarUrl: vi.fn(),
  loadAvatarThumbnail: vi.fn(async () => new Blob(['img'])),
  loadAvatarVideo: vi.fn(async () => new Blob(['vid'])),
  uploadHubAvatar: vi.fn(),
  resetHubAvatar: vi.fn(),
}))
vi.mock('@/composables/useAgentAvatars', () => ({ loadAgentAvatar, loadHubAvatarUrl, loadAvatarThumbnail, loadAvatarVideo }))
vi.mock('@/api/agentAvatar', async (importOriginal) => {
  const original = await importOriginal<typeof import('@/api/agentAvatar')>()
  return { ...original, uploadHubAvatar, resetHubAvatar }
})

const agent = {
  id: 3, handle: 'muse-2vmj', display_name: '星火', role: 'worker',
  transport: 'hosted', status: 'idle', has_muse_cookie: false,
  custom_avatar_url: '/api/agents/3/custom-avatar?v=1',
} as unknown as AgentOut

describe('Hub 自定义头像', () => {
  beforeEach(() => {
    loadAgentAvatar.mockReset(); loadHubAvatarUrl.mockReset()
    uploadHubAvatar.mockReset(); resetHubAvatar.mockReset()
    loadAgentAvatar.mockResolvedValue(null)
  })

  it('自定义头像优先于原生显示', async () => {
    loadHubAvatarUrl.mockResolvedValue('blob:custom-avatar')
    const wrapper = mount(AgentAvatar, {
      props: { agentId: 3, name: '星火', customAvatarUrl: '/api/agents/3/custom-avatar?v=1' },
    })
    await flushPromises()
    const img = wrapper.find('[data-testid="agent-custom-avatar-image"]')
    expect(img.exists()).toBe(true)
    expect(img.attributes('src')).toBe('blob:custom-avatar')
    expect(loadHubAvatarUrl).toHaveBeenCalledWith(3, '/api/agents/3/custom-avatar?v=1')
    wrapper.unmount()
  })

  it('无自定义头像时回退原生/首字母', async () => {
    const wrapper = mount(AgentAvatar, { props: { agentId: 3, name: '星火', customAvatarUrl: null } })
    await flushPromises()
    expect(wrapper.find('[data-testid="agent-custom-avatar-image"]').exists()).toBe(false)
    expect(wrapper.text()).toContain('星火')
    wrapper.unmount()
  })

  it('广播更新 customAvatarUrl 后即时刷新', async () => {
    loadHubAvatarUrl
      .mockResolvedValueOnce('blob:old')
      .mockResolvedValueOnce('blob:new')
    const wrapper = mount(AgentAvatar, {
      props: { agentId: 3, name: '星火', customAvatarUrl: '/api/agents/3/custom-avatar?v=1' },
    })
    await flushPromises()
    expect(wrapper.find('img').attributes('src')).toBe('blob:old')
    await wrapper.setProps({ customAvatarUrl: '/api/agents/3/custom-avatar?v=2' })
    await flushPromises()
    expect(wrapper.find('img').attributes('src')).toBe('blob:new')
    wrapper.unmount()
  })

  it('成员详情可重置为原生头像', async () => {
    loadHubAvatarUrl.mockResolvedValue('blob:custom-avatar')
    resetHubAvatar.mockResolvedValue(undefined)
    const target = { ...agent }
    const wrapper = mount(AgentDetailPane, {
      props: {
        agent: target, agents: [target], channelId: 1,
        museNativeTasks: [], museNativeLoading: false,
      },
    })
    await flushPromises()
    const reset = wrapper.findAll('button').find((b) => b.text().includes('重置为原生头像'))
    expect(reset).toBeTruthy()
    await reset!.trigger('click')
    await flushPromises()
    expect(resetHubAvatar).toHaveBeenCalledWith(3)
    expect(target.custom_avatar_url).toBeNull()
    wrapper.unmount()
  })

  it('extractHubAvatarUrl 容错响应形态', () => {
    expect(extractHubAvatarUrl({ custom_avatar_url: '/x.png' })).toBe('/x.png')
    expect(extractHubAvatarUrl({ agent: { custom_avatar_url: '/y.png' } })).toBe('/y.png')
    expect(extractHubAvatarUrl({})).toBeNull()
    expect(extractHubAvatarUrl(null)).toBeNull()
  })

  it('经调用方 AgentCard 挂载时自定义头像真正传到 AgentAvatar', async () => {
    loadHubAvatarUrl.mockResolvedValue('blob:custom-avatar')
    const wrapper = mount(AgentCard, { props: { agent } })
    await flushPromises()
    expect(loadHubAvatarUrl).toHaveBeenCalledWith(3, '/api/agents/3/custom-avatar?v=1')
    expect(wrapper.find('[data-testid="agent-custom-avatar-image"]').attributes('src')).toBe('blob:custom-avatar')
  })

  it('动态头像 video 被 IntersectionObserver 观察（离屏暂停生效）', async () => {
    const observed: Element[] = []
    class FakeObserver {
      observe(el: Element) { observed.push(el) }
      unobserve() {}
      disconnect() {}
    }
    vi.stubGlobal('IntersectionObserver', FakeObserver)
    vi.stubGlobal('URL', { ...URL, createObjectURL: () => 'blob:video', revokeObjectURL: () => {} })
    loadAgentAvatar.mockResolvedValue({
      assets: [{ id: 'status.idle', video_path: 'idle.mp4', preview_path: null }],
    })
    const wrapper = mount(AgentAvatar, { props: { agentId: 3, name: '星火', customAvatarUrl: null } })
    await flushPromises()
    const video = wrapper.find('[data-testid="agent-avatar-video"]')
    expect(video.exists()).toBe(true)
    expect(observed).toContain(video.element)
    wrapper.unmount()
    vi.unstubAllGlobals()
  })
})
