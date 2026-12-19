import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import AdminMentionsButton from '@/components/chat/AdminMentionsButton.vue'
import MessageBubble from '@/components/chat/MessageBubble.vue'
import { hasAdminMention, parseMarkdownBlocks } from '@/utils/markdown'
import { normalizeAdminMentions } from '@/api/mentions'
import type { MessageOut } from '@/types/muse'

const { listMine, markRead, markAllRead } = vi.hoisted(() => ({ listMine: vi.fn(), markRead: vi.fn(), markAllRead: vi.fn() }))
vi.mock('@/api/mentions', async (importOriginal) => {
  const original = await importOriginal<typeof import('@/api/mentions')>()
  return { ...original, mentionApi: { listMine, markRead, markAllRead } }
})
vi.mock('@/api/channels', () => ({
  channelApi: { toggleReaction: vi.fn(async () => ({ reactions: [] })) },
}))

describe('@admin 高亮', () => {
  it('正文 @admin 琥珀色 chip，与 @智能体 蓝色区分', () => {
    const html = parseMarkdownBlocks('@admin 结果好了，@muse-63rw 已合并').map((b) => b.html).join('')
    expect(html).toContain('mention-admin')
    expect(html).toContain('@admin</span>')
    expect(html).toContain('bg-[#E1EAFF]')
    expect(html).toContain('@muse-63rw</span>')
  })

  it('@智能体显示备注名而非唯一 ID，handle 保留在 title，未知 handle 原样', () => {
    const html = parseMarkdownBlocks('@muse-2vmj 已推送，@muse-unknown 也看看', {
      mentionNames: { 'muse-2vmj': '星火' },
    }).map((b) => b.html).join('')
    expect(html).toContain('@星火</span>')
    expect(html).toContain('title="@muse-2vmj"')
    expect(html).toContain('@muse-unknown</span>')
    // 转义的讨论提及仍显示 handle，不换备注名
    const escaped = parseMarkdownBlocks('讨论 \\@muse-2vmj', {
      mentionNames: { 'muse-2vmj': '星火' },
    }).map((b) => b.html).join('')
    expect(escaped).toContain('@muse-2vmj')
    expect(escaped).not.toContain('@星火')
  })

  it('@administrator 不误判，代码块内不算提及', () => {
    expect(hasAdminMention('@admin 请拍板')).toBe(true)
    expect(hasAdminMention('请 @admin，谢谢')).toBe(true)
    expect(hasAdminMention('@administrator 不是')).toBe(false)
    expect(hasAdminMention('`@admin` 示例')).toBe(false)
    expect(hasAdminMention('```\n@admin\n```')).toBe(false)
  })


  it('\\@handle 转义显示为 @handle 且不高亮，代码内 @ 不亮', () => {
    const html = parseMarkdownBlocks('讨论 \\@muse-63rw 和 \\@admin 这个功能，`@muse-2vmj` 在代码里')
      .map((b) => b.html).join('')
    expect(html).toContain('@muse-63rw')
    expect(html).toContain('@admin')
    expect(html).not.toContain('\\@')
    expect(html).not.toContain('mention-admin')
    expect(html).not.toContain('bg-[#E1EAFF]')
    expect(hasAdminMention('\\@admin 只是讨论')).toBe(false)
    expect(hasAdminMention('\\@admin 讨论，但 @admin 这条是真的')).toBe(true)
  })

  it('含 @admin 的智能体气泡带左边框标记', () => {
    const msg = {
      id: 1, channel_id: 1, thread_id: null, sender_type: 'agent', sender_id: 3,
      sender_name: '阿枢', msg_type: 'chat', content: '@admin 部署完成，请验收',
      mentions: [], task_id: null, hop_count: 0, created_at: '2026-12-18T07:00:00Z', meta: {},
    } as unknown as MessageOut
    const wrapper = mount(MessageBubble, { props: { msg } })
    expect(wrapper.find('.mention-admin-bubble').exists()).toBe(true)
    expect(wrapper.find('.mention-admin').exists()).toBe(true)
    wrapper.unmount()
  })

  it('normalize 容错列表与未读数', () => {
    const result = normalizeAdminMentions({
      items: [{ message_id: 5, sender_name: '阿枢', content: '@admin 好了', created_at: '2026-12-18T07:00:00Z', read: false }],
      unread_count: 1,
    })
    expect(result.unreadCount).toBe(1)
    expect(result.items[0].messageId).toBe(5)
  })
})

describe('AdminMentionsButton @我的入口', () => {
  beforeEach(() => {
    listMine.mockReset(); markRead.mockReset(); markAllRead.mockReset()
  })

  it('显示未读角标，点开列表，点击跳转并标记已读', async () => {
    listMine.mockResolvedValue({
      items: [
        { messageId: 42, senderName: '阿枢', summary: '@admin 结果好了', createdAt: '2026-12-18T07:00:00Z', read: false },
        { messageId: 40, senderName: '星火', summary: '@admin 已推送', createdAt: '2026-12-18T06:00:00Z', read: true },
      ],
      unreadCount: 1,
    })
    markRead.mockResolvedValue({})
    const wrapper = mount(AdminMentionsButton, { props: { channelId: 7 } })
    await flushPromises()
    expect(wrapper.text()).toContain('@我的')
    expect(wrapper.text()).toContain('1')

    await wrapper.find('button').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('阿枢')
    expect(wrapper.text()).toContain('@admin 结果好了')

    const item = wrapper.findAll('button').find((b) => b.text().includes('结果好了'))
    await item!.trigger('click')
    await flushPromises()
    expect(wrapper.emitted('jumpMessage')).toEqual([[42]])
    expect(markRead).toHaveBeenCalledWith(7, 42)
    wrapper.unmount()
  })

  it('手机端下拉全宽定位不溢出屏幕，桌面端仍锚定按钮', async () => {
    listMine.mockResolvedValue({ items: [], unreadCount: 0 })
    const wrapper = mount(AdminMentionsButton, { props: { channelId: 7 } })
    await flushPromises()
    await wrapper.find('button').trigger('click')
    await flushPromises()
    const dropdown = wrapper.find('[data-testid="mentions-dropdown"]')
    expect(dropdown.exists()).toBe(true)
    const classes = dropdown.classes()
    expect(classes).toContain('fixed')
    expect(classes).toContain('inset-x-3')
    expect(classes).toContain('sm:absolute')
    expect(classes).toContain('sm:w-[300px]')
    wrapper.unmount()
  })

  it('后端未就绪时入口隐藏不白屏', async () => {
    listMine.mockRejectedValue(new Error('404'))
    const wrapper = mount(AdminMentionsButton, { props: { channelId: 7 } })
    await flushPromises()
    expect(wrapper.find('button').exists()).toBe(false)
    wrapper.unmount()
  })

  it('空态显示暂无', async () => {
    listMine.mockResolvedValue({ items: [], unreadCount: 0 })
    const wrapper = mount(AdminMentionsButton, { props: { channelId: 7 } })
    await flushPromises()
    await wrapper.find('button').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('暂无 @admin 的消息')
    wrapper.unmount()
  })

  it('角标封顶 99+，全部标记已读后即时清零', async () => {
    listMine.mockResolvedValue({
      items: [{ messageId: 42, senderName: '天枢', summary: '@admin 好了', createdAt: '2026-12-18T07:00:00Z', read: false }],
      unreadCount: 150,
    })
    markAllRead.mockResolvedValue({})
    const wrapper = mount(AdminMentionsButton, { props: { channelId: 7 } })
    await flushPromises()
    expect(wrapper.text()).toContain('99+')
    await wrapper.find('button').trigger('click')
    await flushPromises()
    const readAll = wrapper.find('[data-testid="mentions-read-all"]')
    expect(readAll.exists()).toBe(true)
    await readAll.trigger('click')
    await flushPromises()
    expect(markAllRead).toHaveBeenCalledWith(7)
    expect(wrapper.text()).not.toContain('99+')
    expect(wrapper.find('[data-testid="mentions-read-all"]').exists()).toBe(false)
    wrapper.unmount()
  })
})
