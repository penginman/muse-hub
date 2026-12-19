import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import ChatComposer from '@/components/chat/ChatComposer.vue'
import VoiceDictationButton from '@/components/chat/VoiceDictationButton.vue'
import type { AgentOut, ChannelOut, MessageAttachment, MessageOut } from '@/types/muse'
import { COMPOSER_DRAFTS_KEY, loadComposerDrafts, saveComposerDrafts } from '@/utils/composerDrafts'

const upload = vi.fn()
vi.mock('@/api/media', () => ({ mediaApi: { upload: (...args: unknown[]) => upload(...args) } }))

const agent = { id: 7, handle: 'muse', display_name: 'Muse', transport: 'muse_direct' } as AgentOut
const channel = (id: number): ChannelOut => ({
  id, slug: String(id), name: `频道${id}`, topic: '', channel_type: 'group',
  dm_agent_id: null, is_muted: false, max_hops: 6, created_at: '2026-01-01T00:00:00Z', members: [],
})
const attachment = (name: string): MessageAttachment => ({
  file_id: `f-${name}`, url: `/api/media/${name}`, filename: name, mime: 'image/png', kind: 'image', size: 10,
})
const humanMessage = (id: number, content: string): MessageOut => ({
  id, channel_id: 1, thread_id: null, sender_type: 'human', sender_id: null, sender_name: '我',
  msg_type: 'chat', content, mentions: [], task_id: null, hop_count: 0, created_at: '2026-01-01T00:00:00Z',
})

describe('ChatComposer 输入与多频道隔离', () => {
  beforeEach(() => {
    localStorage.clear()
    upload.mockReset()
    upload.mockImplementation(async (file: File) => attachment(file.name))
  })
  afterEach(() => {
    vi.useRealTimers()
    vi.restoreAllMocks()
  })

  it('中文选词回车不发送，手机 Enter 换行，桌面 Enter 发送', async () => {
    const wrapper = mount(ChatComposer, { props: { channel: channel(1), channelMembers: [agent] } })
    const textarea = wrapper.get('textarea')
    await textarea.setValue('候选词')
    textarea.element.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', isComposing: true, bubbles: true }))
    expect(wrapper.emitted('send')).toBeUndefined()

    Object.defineProperty(window, 'matchMedia', {
      configurable: true,
      value: () => ({ matches: true, addEventListener: () => {}, removeEventListener: () => {} }),
    })
    await textarea.trigger('keydown', { key: 'Enter' })
    expect(wrapper.emitted('send')).toBeUndefined()

    Object.defineProperty(window, 'matchMedia', { configurable: true, value: () => ({ matches: false }) })
    await textarea.trigger('keydown', { key: 'Enter' })
    expect((wrapper.emitted('send') as unknown[][]).length).toBe(1)
    wrapper.unmount()
  })

  it('@中文备注可筛选，下拉备注在前、handle 在后，选中插入 handle', async () => {
    const members = [
      { id: 1, handle: 'muse-63rw', display_name: '阿枢', role: 'coordinator', status: 'idle', transport: 'muse_direct' },
      { id: 2, handle: 'muse-26ty', display_name: '阿拓', role: 'worker', status: 'idle', transport: 'muse_direct' },
      { id: 3, handle: 'muse-2vmj', display_name: '星火', role: 'worker', status: 'idle', transport: 'muse_direct' },
    ] as AgentOut[]
    const wrapper = mount(ChatComposer, { props: { channel: channel(1), channelMembers: members } })
    const textarea = wrapper.get('textarea')
    await textarea.setValue('@阿')
    const candidates = wrapper.findAll('button').filter((b) => b.text().includes('@muse-'))
    expect(candidates.map((b) => b.text())).toHaveLength(2)
    expect(candidates[0].text().indexOf('阿枢')).toBeLessThan(candidates[0].text().indexOf('@muse-63rw'))
    await candidates[0].trigger('click')
    expect(textarea.element.value).toBe('@muse-63rw ')

    await textarea.setValue('@阿枢')
    expect(wrapper.findAll('button').filter((b) => b.text().includes('@muse-'))).toHaveLength(1)
    await textarea.setValue('@muse-63rw')
    expect(wrapper.findAll('button').filter((b) => b.text().includes('@muse-63rw'))).toHaveLength(1)
    wrapper.unmount()
  })

  it('@下拉点击外部关闭，草稿保留，重新聚焦或继续输入再打开', async () => {
    const members = [
      { id: 3, handle: 'muse-2vmj', display_name: '星火', role: 'worker', status: 'idle', transport: 'muse_direct' },
    ] as AgentOut[]
    const wrapper = mount(ChatComposer, {
      props: { channel: channel(1), channelMembers: members },
      attachTo: document.body,
    })
    const textarea = wrapper.get('textarea')
    await textarea.setValue('@星')
    expect(wrapper.find('[data-testid="mention-dropdown"]').exists()).toBe(true)

    document.body.dispatchEvent(new MouseEvent('pointerdown', { bubbles: true }))
    await wrapper.vm.$nextTick()
    expect(wrapper.find('[data-testid="mention-dropdown"]').exists()).toBe(false)
    expect(textarea.element.value).toBe('@星')

    await textarea.trigger('focus')
    expect(wrapper.find('[data-testid="mention-dropdown"]').exists()).toBe(true)

    document.body.dispatchEvent(new MouseEvent('pointerdown', { bubbles: true }))
    await wrapper.vm.$nextTick()
    expect(wrapper.find('[data-testid="mention-dropdown"]').exists()).toBe(false)
    await textarea.setValue('@星火')
    expect(wrapper.find('[data-testid="mention-dropdown"]').exists()).toBe(true)
    wrapper.unmount()
  })

  it('发送失败保留草稿，超时后提示且可再次发送', async () => {
    vi.useFakeTimers()
    const wrapper = mount(ChatComposer, { props: { channel: channel(1), channelMembers: [agent] } })
    await wrapper.get('textarea').setValue('不能丢的草稿')
    await wrapper.get('[aria-label="发送消息"]').trigger('click')
    expect((wrapper.emitted('send') as unknown[][]).length).toBe(1)
    expect(wrapper.get('textarea').element.value).toBe('不能丢的草稿')

    vi.advanceTimersByTime(15000)
    await flushPromises()
    const toasts = wrapper.emitted('toast') as unknown[][]
    const lastToast = toasts[toasts.length - 1]?.[0] as { text: string }
    expect(lastToast.text).toContain('草稿已保留')
    expect(wrapper.get('textarea').element.value).toBe('不能丢的草稿')
    expect(wrapper.get('[aria-label="发送消息"]').attributes('disabled')).toBeUndefined()
    wrapper.unmount()
  })

  it('发送成功后只清空已成功的那条草稿', async () => {
    const wrapper = mount(ChatComposer, { props: { channel: channel(1), channelMembers: [agent] } })
    await wrapper.get('textarea').setValue('成功消息')
    await wrapper.get('[aria-label="发送消息"]').trigger('click')
    await wrapper.get('textarea').setValue('成功消息后续输入')
    await wrapper.setProps({ messages: [humanMessage(99, '成功消息')] })
    await flushPromises()
    expect(wrapper.get('textarea').element.value).toBe('后续输入')
    wrapper.unmount()
  })

  it('切换频道保留各自附件，移除附件不触发发送', async () => {
    const wrapper = mount(ChatComposer, { props: { channel: channel(1), channelMembers: [agent] } })
    await (wrapper.vm as unknown as { uploadFiles: (f: File[]) => Promise<void> }).uploadFiles([
      new File(['x'], '2026年第三季度产品复盘与下一步计划.pdf', { type: 'application/pdf' }),
    ])
    await flushPromises()
    expect(wrapper.text()).toContain('…')
    expect(wrapper.text()).toContain('.pdf')

    await wrapper.setProps({ channel: channel(2), channelMembers: [agent] })
    expect(wrapper.find('[aria-label^="移除"]').exists()).toBe(false)
    await wrapper.setProps({ channel: channel(1), channelMembers: [agent] })
    expect(wrapper.find('[aria-label^="移除"]').exists()).toBe(true)

    await wrapper.get('[aria-label^="移除"]').trigger('click')
    expect(wrapper.find('[aria-label^="移除"]').exists()).toBe(false)
    expect(wrapper.emitted('send')).toBeUndefined()
    wrapper.unmount()
  })

  it('同一 Agent 两频道延迟转写只追加原频道草稿且不抢焦点', async () => {
    const wrapper = mount(ChatComposer, { props: { channel: channel(1), channelMembers: [agent] } })
    await wrapper.get('textarea').setValue('原稿')
    await wrapper.setProps({ channel: channel(2), channelMembers: [agent] })
    await wrapper.get('textarea').setValue('另一条')
    wrapper.getComponent(VoiceDictationButton).vm.$emit('transcribed', '补充', { agentId: 7, channelId: 1, requestId: 1 })
    await flushPromises()
    expect(wrapper.get('textarea').element.value).toBe('另一条')
    expect(wrapper.emitted('send')).toBeUndefined()

    await wrapper.setProps({ channel: channel(1), channelMembers: [agent] })
    expect(wrapper.get('textarea').element.value).toBe('原稿补充')
    wrapper.unmount()
  })

  it('纯附件发送期间禁用发送按钮，避免连点重发', async () => {
    const wrapper = mount(ChatComposer, { props: { channel: channel(1), channelMembers: [agent] } })
    await (wrapper.vm as unknown as { uploadFiles: (f: File[]) => Promise<void> }).uploadFiles([
      new File(['x'], 'shot.png', { type: 'image/png' }),
    ])
    await flushPromises()
    const sendBtn = wrapper.get('[aria-label="发送消息"]')
    await sendBtn.trigger('click')
    expect(sendBtn.attributes('disabled')).toBeDefined()
    await sendBtn.trigger('click')
    expect((wrapper.emitted('send') as unknown[][]).length).toBe(1)
    wrapper.unmount()
  })

  it('跨频道连续发送时各频道超时独立清理，不互相覆盖', async () => {
    vi.useFakeTimers()
    const wrapper = mount(ChatComposer, { props: { channel: channel(1), channelMembers: [agent] } })
    await wrapper.get('textarea').setValue('频道1消息')
    await wrapper.get('[aria-label="发送消息"]').trigger('click')
    expect(wrapper.get('[aria-label="发送消息"]').attributes('disabled')).toBeDefined()

    await wrapper.setProps({ channel: channel(2), channelMembers: [agent] })
    await wrapper.get('textarea').setValue('频道2消息')
    await wrapper.get('[aria-label="发送消息"]').trigger('click')

    vi.advanceTimersByTime(15000)
    await flushPromises()
    await wrapper.setProps({ channel: channel(1), channelMembers: [agent] })
    expect(wrapper.get('[aria-label="发送消息"]').attributes('disabled')).toBeUndefined()
    wrapper.unmount()
  })

  it('发送状态锁阻止 Enter 连按重复发送，超时后恢复', async () => {
    vi.useFakeTimers()
    const wrapper = mount(ChatComposer, { props: { channel: channel(1), channelMembers: [agent] } })
    const textarea = wrapper.get('textarea')
    await textarea.setValue('连按一次')
    await textarea.trigger('keydown', { key: 'Enter' })
    await textarea.trigger('keydown', { key: 'Enter' })
    expect((wrapper.emitted('send') as unknown[][]).length).toBe(1)
    vi.advanceTimersByTime(15000)
    await flushPromises()
    expect(wrapper.get('[aria-label="发送消息"]').attributes('disabled')).toBeUndefined()
    wrapper.unmount()
  })

  it('拖入文件时显示虚线提示，松手后上传', async () => {
    const wrapper = mount(ChatComposer, { props: { channel: channel(1), channelMembers: [agent] } })
    const file = new File(['x'], '拖拽图.png', { type: 'image/png' })
    await wrapper.trigger('dragenter', { dataTransfer: { types: ['Files'], files: [file] } })
    expect(wrapper.text()).toContain('松开即可上传附件')
    await wrapper.trigger('drop', { dataTransfer: { types: ['Files'], files: [file] } })
    await flushPromises()
    expect(upload).toHaveBeenCalledWith(file)
    expect(wrapper.text()).not.toContain('松开即可上传附件')
    wrapper.unmount()
  })

  it('草稿按频道存本地，刷新/重挂载后恢复，发送成功后清除', async () => {
    vi.useFakeTimers()
    const first = mount(ChatComposer, { props: { channel: channel(1), channelMembers: [agent], messages: [] } })
    await first.get('textarea').setValue('没发出去的草稿')
    await vi.advanceTimersByTimeAsync(350)
    expect(loadComposerDrafts()).toEqual({ 1: '没发出去的草稿' })
    first.unmount()

    // Simulate refresh: a fresh mount restores the draft for its channel only.
    const second = mount(ChatComposer, { props: { channel: channel(2), channelMembers: [agent], messages: [] } })
    expect(second.get('textarea').element.value).toBe('')
    await second.setProps({ channel: channel(1) })
    expect(second.get('textarea').element.value).toBe('没发出去的草稿')

    await second.get('[aria-label="发送消息"]').trigger('click')
    expect((second.emitted('send') as unknown[][]).length).toBe(1)
    await second.setProps({ messages: [humanMessage(9, '没发出去的草稿')] })
    await vi.advanceTimersByTimeAsync(350)
    expect(second.get('textarea').element.value).toBe('')
    expect(loadComposerDrafts()).toEqual({})
    second.unmount()
  })

  it('草稿存储容错：坏数据忽略、空草稿不落盘', () => {
    localStorage.setItem(COMPOSER_DRAFTS_KEY, '{broken json')
    expect(loadComposerDrafts()).toEqual({})
    saveComposerDrafts({ 1: '', 2: '保留' })
    expect(loadComposerDrafts()).toEqual({ 2: '保留' })
    saveComposerDrafts({})
    expect(localStorage.getItem(COMPOSER_DRAFTS_KEY)).toBeNull()
  })

  it('发送失败回调 onFail 立即解除发送锁，且不再触发 15 秒超时提示', async () => {
    vi.useFakeTimers()
    const wrapper = mount(ChatComposer, { props: { channel: channel(1), channelMembers: [agent] } })
    await wrapper.get('textarea').setValue('待解锁草稿')
    await wrapper.get('[aria-label="发送消息"]').trigger('click')
    expect(wrapper.get('[aria-label="发送消息"]').attributes('disabled')).toBeDefined()
    const payload = (wrapper.emitted('send') as unknown[][])[0][0] as { onFail?: () => void }
    expect(typeof payload.onFail).toBe('function')
    payload.onFail!()
    await flushPromises()
    expect(wrapper.get('[aria-label="发送消息"]').attributes('disabled')).toBeUndefined()
    vi.advanceTimersByTime(15000)
    await flushPromises()
    expect(wrapper.emitted('toast')).toBeUndefined()
    wrapper.unmount()
  })

  it('离线入队回调 onQueued 清草稿并解除发送锁', async () => {
    const wrapper = mount(ChatComposer, { props: { channel: channel(1), channelMembers: [agent] } })
    await wrapper.get('textarea').setValue('离线排队消息')
    await wrapper.get('[aria-label="发送消息"]').trigger('click')
    const payload = (wrapper.emitted('send') as unknown[][])[0][0] as { onQueued?: () => void }
    expect(typeof payload.onQueued).toBe('function')
    payload.onQueued!()
    await flushPromises()
    expect((wrapper.get('textarea').element as HTMLTextAreaElement).value).toBe('')
    // Sending lock released: typing again re-enables send.
    await wrapper.get('textarea').setValue('下一条')
    expect(wrapper.get('[aria-label="发送消息"]').attributes('disabled')).toBeUndefined()
    wrapper.unmount()
  })

  it('一次选择 5 个文件时提示上限并只上传前 4 个', async () => {
    const wrapper = mount(ChatComposer, { props: { channel: channel(1), channelMembers: [agent] } })
    const files = ['a', 'b', 'c', 'd', 'e'].map((name) => new File(['x'], `${name}.png`, { type: 'image/png' }))
    await (wrapper.vm as unknown as { uploadFiles: (f: File[]) => Promise<void> }).uploadFiles(files)
    await flushPromises()
    expect(upload).toHaveBeenCalledTimes(4)
    const firstToast = (wrapper.emitted('toast') as unknown[][])[0][0] as { text: string }
    expect(firstToast.text).toBe('单次最多上传 4 个文件，已取前 4 个')
    wrapper.unmount()
  })
})
