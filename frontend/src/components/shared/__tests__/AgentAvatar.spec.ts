import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import AgentAvatar from '@/components/shared/AgentAvatar.vue'
import { clearAgentAvatarCache } from '@/composables/useAgentAvatars'
import { setAvatarMotion } from '@/composables/useAvatarMotion'

const nativeProfile = vi.fn()
const avatarThumbnail = vi.fn()
const avatarVideo = vi.fn()

vi.mock('@/api/voiceAvatarDiag', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/api/voiceAvatarDiag')>()
  return {
    ...actual,
    nativeProfile: (...args: unknown[]) => nativeProfile(...args),
    avatarThumbnail: (...args: unknown[]) => avatarThumbnail(...args),
    avatarVideo: (...args: unknown[]) => avatarVideo(...args),
  }
})

const avatar = {
  revision: 'r_1', display_id: 'hatch', active_id: 'hatch', features: [], assets: [
    { id: 'status.idle', name: 'idle', kind: '', selected: false, preview_path: 'assets/avatar/idle.png', video_path: 'assets/avatar/idle.mp4' },
  ], updated_ms: null,
}

describe('AgentAvatar', () => {
  beforeEach(() => {
    nativeProfile.mockReset()
    avatarThumbnail.mockReset()
    avatarVideo.mockReset()
    clearAgentAvatarCache()
    setAvatarMotion(true)
    URL.createObjectURL = vi.fn(() => 'blob:agent-avatar') as unknown as typeof URL.createObjectURL
    URL.revokeObjectURL = vi.fn() as unknown as typeof URL.revokeObjectURL
  })

  it('plays the idle animation video when motion is on', async () => {
    nativeProfile.mockResolvedValue({ avatar })
    avatarThumbnail.mockResolvedValue(new Blob(['p'], { type: 'image/png' }))
    avatarVideo.mockResolvedValue(new Blob(['v'], { type: 'video/mp4' }))
    const wrapper = mount(AgentAvatar, { props: { agentId: 1, name: 'Muse' } })
    await flushPromises()
    expect(wrapper.find('[data-testid="agent-avatar-video"]').exists()).toBe(true)
    expect(avatarVideo).toHaveBeenCalledWith(1, 'assets/avatar/idle.mp4')
    wrapper.unmount()
  })

  it('uses the still preview when motion is off', async () => {
    setAvatarMotion(false)
    nativeProfile.mockResolvedValue({ avatar })
    avatarThumbnail.mockResolvedValue(new Blob(['p'], { type: 'image/png' }))
    const wrapper = mount(AgentAvatar, { props: { agentId: 1, name: 'Muse' } })
    await flushPromises()
    expect(wrapper.find('[data-testid="agent-avatar-video"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="agent-avatar-image"]').exists()).toBe(true)
    expect(avatarVideo).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('keeps initials when the avatar has no assets', async () => {
    setAvatarMotion(false)
    nativeProfile.mockResolvedValue({ avatar: { ...avatar, assets: [] } })
    const wrapper = mount(AgentAvatar, { props: { agentId: 1, name: 'Muse' } })
    await flushPromises()
    expect(wrapper.text()).toContain('MU')
    wrapper.unmount()
  })

  it('plays the making_something scene video while generating an image', async () => {
    nativeProfile.mockResolvedValue({
      avatar: {
        ...avatar,
        assets: [
          avatar.assets[0],
          { id: 'status.making_something', name: 'making', kind: '', selected: false, preview_path: '', video_path: 'assets/avatar/making.mp4' },
        ],
      },
    })
    avatarVideo.mockResolvedValue(new Blob(['v'], { type: 'video/mp4' }))
    const wrapper = mount(AgentAvatar, {
      props: { agentId: 1, name: 'Muse', agentStatus: 'working', agentStep: '正在生成图片/视频中...', agentProgress: 30 },
    })
    await flushPromises()
    expect(avatarVideo).toHaveBeenCalledWith(1, 'assets/avatar/making.mp4')
    wrapper.unmount()
  })

  it('keeps the previous video on screen until the next scene video is ready', async () => {
    let n = 0
    URL.createObjectURL = vi.fn(() => `blob:avatar-${++n}`) as unknown as typeof URL.createObjectURL
    nativeProfile.mockResolvedValue({
      avatar: {
        ...avatar,
        assets: [avatar.assets[0], { id: 'status.making_something', name: 'making', kind: '', selected: false, preview_path: '', video_path: 'assets/avatar/making.mp4' }],
      },
    })
    avatarThumbnail.mockResolvedValue(new Blob(['p'], { type: 'image/png' }))
    avatarVideo.mockResolvedValueOnce(new Blob(['v'], { type: 'video/mp4' }))
    let finish: ((blob: Blob) => void) | undefined
    avatarVideo.mockImplementationOnce(() => new Promise((resolve) => { finish = resolve }))
    const wrapper = mount(AgentAvatar, { props: { agentId: 1, name: 'Muse' } })
    await flushPromises()
    const before = wrapper.get('[data-testid="agent-avatar-video"]').attributes('src')
    await wrapper.setProps({ agentStatus: 'working', agentStep: '正在生成图片/视频中...' })
    await flushPromises()
    expect(wrapper.get('[data-testid="agent-avatar-video"]').attributes('src')).toBe(before)
    finish!(new Blob(['v2'], { type: 'video/mp4' }))
    await flushPromises()
    expect(wrapper.get('[data-testid="agent-avatar-video"]').attributes('src')).not.toBe(before)
    wrapper.unmount()
  })

  it('reuses the unchanged preview instead of refetching it on scene change', async () => {
    nativeProfile.mockResolvedValue({
      avatar: {
        ...avatar,
        assets: [avatar.assets[0], { id: 'status.making_something', name: 'making', kind: '', selected: false, preview_path: '', video_path: 'assets/avatar/making.mp4' }],
      },
    })
    avatarThumbnail.mockResolvedValue(new Blob(['p'], { type: 'image/png' }))
    avatarVideo.mockResolvedValue(new Blob(['v'], { type: 'video/mp4' }))
    const wrapper = mount(AgentAvatar, { props: { agentId: 1, name: 'Muse' } })
    await flushPromises()
    await wrapper.setProps({ agentStatus: 'working', agentStep: '正在生成图片/视频中...' })
    await flushPromises()
    expect(avatarThumbnail).toHaveBeenCalledTimes(1)
    wrapper.unmount()
  })

  it('shares one thumbnail and video fetch across many avatars', async () => {
    nativeProfile.mockResolvedValue({ avatar })
    avatarThumbnail.mockResolvedValue(new Blob(['p'], { type: 'image/png' }))
    avatarVideo.mockResolvedValue(new Blob(['v'], { type: 'video/mp4' }))
    const wrappers = [1, 2, 3].map(() => mount(AgentAvatar, { props: { agentId: 7, name: 'Muse' } }))
    await flushPromises()
    expect(avatarThumbnail).toHaveBeenCalledTimes(1)
    expect(avatarVideo).toHaveBeenCalledTimes(1)
    wrappers.forEach((wrapper) => wrapper.unmount())
  })

  it('skips native profile requests when enableNative is false', async () => {
    const wrapper = mount(AgentAvatar, { props: { agentId: 1, name: 'Muse', enableNative: false } })
    await flushPromises()
    expect(nativeProfile).not.toHaveBeenCalled()
    expect(avatarThumbnail).not.toHaveBeenCalled()
    expect(wrapper.text()).toContain('MU')
    wrapper.unmount()
  })
})
