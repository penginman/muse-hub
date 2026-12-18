import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import MessageBubble from '@/components/chat/MessageBubble.vue'
import { SPEECH_MESSAGES } from '@/api/voiceAvatarDiag'
import type { MessageOut } from '@/types/messages'

vi.mock('@/api/channels', () => ({
  channelApi: { toggleReaction: vi.fn(async () => ({ reactions: [] })) },
}))

const AUDIO_BYTES = new Uint8Array([0x52, 0x49, 0x46, 0x46, 0, 0, 0, 0, 0x57, 0x41, 0x56, 0x45])

function audioResponse(bytes = AUDIO_BYTES, type = 'audio/wav'): Response {
  return {
    ok: true,
    status: 200,
    headers: { get: () => type },
    blob: async () => new Blob([bytes], { type }),
  } as unknown as Response
}

function jsonErrorResponse(status: number, code: string, detail: string): Response {
  return {
    ok: false,
    status,
    headers: { get: () => 'application/json' },
    json: async () => ({ detail, code }),
    blob: async () => new Blob([JSON.stringify({ detail, code })], { type: 'application/json' }),
  } as unknown as Response
}

class FakeAudio {
  static instances: FakeAudio[] = []
  src: string
  paused = false
  playResult: Promise<void> = Promise.resolve()
  private listeners = new Map<string, Array<() => void>>()

  constructor(src: string) {
    this.src = src
    FakeAudio.instances.push(this)
  }

  addEventListener(type: string, fn: () => void): void {
    this.listeners.set(type, [...(this.listeners.get(type) || []), fn])
  }

  removeEventListener(type: string, fn: () => void): void {
    this.listeners.set(type, (this.listeners.get(type) || []).filter((item) => item !== fn))
  }

  pause(): void {
    this.paused = true
  }

  removeAttribute(): void {
    this.src = ''
  }

  play(): Promise<void> {
    return this.playResult
  }

  emit(type: string): void {
    for (const fn of [...(this.listeners.get(type) || [])]) fn()
  }
}

function agentMessage(overrides: Partial<MessageOut> = {}): MessageOut {
  return {
    id: 1,
    channel_id: 1,
    thread_id: null,
    sender_type: 'agent',
    sender_id: 3,
    sender_name: 'muse',
    msg_type: 'chat',
    content: '你好',
    mentions: [],
    task_id: null,
    hop_count: 0,
    created_at: '2026-12-14T00:00:00Z',
    meta: {},
    ...overrides,
  } as unknown as MessageOut
}

function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>((res) => {
    resolve = res
  })
  return { promise, resolve }
}

const fetchMock = vi.fn()
const revokeObjectURL = vi.fn()

function mountBubble(msg = agentMessage()) {
  const wrapper = mount(MessageBubble, { props: { msg } })
  const vm = wrapper.vm as unknown as { toggleSpeak: () => Promise<void> }
  return { wrapper, vm }
}

describe('MessageBubble 原生朗读', () => {
  beforeEach(() => {
    fetchMock.mockReset()
    revokeObjectURL.mockClear()
    FakeAudio.instances = []
    vi.stubGlobal('fetch', fetchMock)
    vi.stubGlobal('Audio', FakeAudio)
    URL.createObjectURL = vi.fn(() => 'blob:speech') as unknown as typeof URL.createObjectURL
    URL.revokeObjectURL = revokeObjectURL as unknown as typeof URL.revokeObjectURL
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('音频生成期间点击停止，迟到的响应不再播放', async () => {
    const pending = deferred<Response>()
    fetchMock.mockReturnValue(pending.promise)
    const { vm } = mountBubble()

    const running = vm.toggleSpeak()
    await flushPromises()
    await vm.toggleSpeak()

    pending.resolve(audioResponse())
    await running
    await flushPromises()

    expect(FakeAudio.instances).toHaveLength(0)
    const init = fetchMock.mock.calls[0][1] as RequestInit
    expect((init.signal as AbortSignal).aborted).toBe(true)
  })

  it('生成中停止后再点一次仍可正常朗读并在结束后复位', async () => {
    const first = deferred<Response>()
    fetchMock.mockReturnValueOnce(first.promise).mockResolvedValueOnce(audioResponse())
    const { wrapper, vm } = mountBubble()

    const firstRun = vm.toggleSpeak()
    await flushPromises()
    expect(wrapper.text()).toContain('停止朗读')
    await vm.toggleSpeak()
    expect(wrapper.text()).toContain('朗读')

    first.resolve(audioResponse())
    await firstRun
    await flushPromises()
    expect(FakeAudio.instances).toHaveLength(0)

    const secondRun = vm.toggleSpeak()
    await flushPromises()
    expect(fetchMock).toHaveBeenCalledTimes(2)
    expect(FakeAudio.instances).toHaveLength(1)
    expect(wrapper.text()).toContain('停止朗读')

    FakeAudio.instances[0].emit('ended')
    await secondRun
    await flushPromises()
    expect(wrapper.text()).toContain('朗读')
    expect(wrapper.text()).not.toContain(SPEECH_MESSAGES.unknown)
    expect(revokeObjectURL).toHaveBeenCalledWith('blob:speech')
  })

  it('400 带 JSON 错误体时显示该失败类别的提示，而不是统一朗读失败', async () => {
    fetchMock.mockResolvedValue(
      jsonErrorResponse(400, 'text_too_long', SPEECH_MESSAGES.text_too_long),
    )
    const { wrapper, vm } = mountBubble()

    await vm.toggleSpeak()
    await flushPromises()

    expect(wrapper.text()).toContain(SPEECH_MESSAGES.text_too_long)
    expect(wrapper.text()).not.toContain('请检查网络或语音服务后重试')
    expect(wrapper.text()).toContain('朗读')
    expect(FakeAudio.instances).toHaveLength(0)
  })

  it('200 空包提示上游空音频且不进入播放态', async () => {
    fetchMock.mockResolvedValue(audioResponse(new Uint8Array()))
    const { wrapper, vm } = mountBubble()

    await vm.toggleSpeak()
    await flushPromises()

    expect(wrapper.text()).toContain(SPEECH_MESSAGES.empty_audio)
    expect(wrapper.text()).toContain('朗读')
    expect(FakeAudio.instances).toHaveLength(0)
  })

  it('200 非音频内容不会被当成音频播放', async () => {
    fetchMock.mockResolvedValue({
      ok: true,
      status: 200,
      headers: { get: () => 'application/json' },
      blob: async () => new Blob(['{"ok":false}'], { type: 'application/json' }),
    } as unknown as Response)
    const { wrapper, vm } = mountBubble()

    await vm.toggleSpeak()
    await flushPromises()

    expect(wrapper.text()).toContain(SPEECH_MESSAGES.not_audio)
    expect(FakeAudio.instances).toHaveLength(0)
  })

  it('浏览器拒绝 play() 时单独提示并复位按钮', async () => {
    fetchMock.mockResolvedValue(audioResponse())
    const { wrapper, vm } = mountBubble()

    const original = FakeAudio.prototype.play
    FakeAudio.prototype.play = function blocked(): Promise<void> {
      return Promise.reject(new DOMException('blocked', 'NotAllowedError'))
    }
    try {
      await vm.toggleSpeak()
      await flushPromises()
    } finally {
      FakeAudio.prototype.play = original
    }

    expect(wrapper.text()).toContain(SPEECH_MESSAGES.playback_blocked)
    expect(wrapper.text()).toContain('朗读')
    expect(FakeAudio.instances[0].paused).toBe(true)
    expect(revokeObjectURL).toHaveBeenCalledWith('blob:speech')
  })

  it('播放中切换频道会停止音频、释放资源并复位按钮', async () => {
    fetchMock.mockResolvedValue(audioResponse())
    const { wrapper, vm } = mountBubble()

    const running = vm.toggleSpeak()
    await flushPromises()
    expect(wrapper.text()).toContain('停止朗读')

    await wrapper.setProps({ msg: agentMessage({ id: 2, channel_id: 2 }) })
    await running
    await flushPromises()

    expect(FakeAudio.instances[0].paused).toBe(true)
    expect(revokeObjectURL).toHaveBeenCalledWith('blob:speech')
    expect(wrapper.text()).toContain('朗读')
  })

  it('卸载时停止播放并释放对象 URL', async () => {
    fetchMock.mockResolvedValue(audioResponse())
    const { wrapper, vm } = mountBubble()

    const running = vm.toggleSpeak()
    await flushPromises()
    wrapper.unmount()
    await running
    await flushPromises()

    expect(FakeAudio.instances[0].paused).toBe(true)
    expect(revokeObjectURL).toHaveBeenCalledWith('blob:speech')
  })

  it('消息不具备原生朗读条件时不发送任何 Agent 请求', async () => {
    const human = mountBubble(agentMessage({ sender_type: 'human', sender_id: 1 }))
    expect(human.wrapper.text()).not.toContain('朗读')
    await human.vm.toggleSpeak()
    await flushPromises()

    const orphan = mountBubble(agentMessage({ sender_id: null }))
    await orphan.vm.toggleSpeak()
    await flushPromises()

    const empty = mountBubble(agentMessage({ content: '   ' }))
    await empty.vm.toggleSpeak()
    await flushPromises()

    expect(fetchMock).not.toHaveBeenCalled()
  })


  it('深色气泡带 bubble-dark 类，选中文字高亮不与黑底融为一体', () => {
    const human = mountBubble(agentMessage({ sender_type: 'human', sender_id: null, content: '选中我试试' }))
    expect(human.wrapper.find('.bubble-dark').exists()).toBe(true)
    const agent = mountBubble(agentMessage({ content: '浅色气泡' }))
    expect(agent.wrapper.find('.bubble-dark').exists()).toBe(false)
  })
})
