import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import MessageReactions from '@/components/chat/MessageReactions.vue'
import { normalizeReactions, groupReactions } from '@/utils/reactions'
import type { AgentOut, MessageOut } from '@/types/muse'

const { toggleReaction } = vi.hoisted(() => ({ toggleReaction: vi.fn() }))
vi.mock('@/api/channels', () => ({ channelApi: { toggleReaction } }))

const agents = [
  { id: 1, handle: 'muse-63rw', display_name: '阿枢' },
  { id: 2, handle: 'muse-2vmj', display_name: '星火' },
] as AgentOut[]

const message = (reactions: NonNullable<MessageOut['meta']>['reactions'], senderType: 'human' | 'agent' = 'agent'): MessageOut => ({
  id: 9, channel_id: 7, thread_id: null, sender_type: senderType,
  sender_id: senderType === 'agent' ? 1 : null, sender_name: '阿枢',
  msg_type: 'chat', content: '收到', mentions: [], task_id: null,
  hop_count: 0, created_at: '2026-12-18T06:00:00Z', meta: { reactions },
})

describe('MessageReactions 表情回应', () => {
  beforeEach(() => {
    toggleReaction.mockReset()
  })

  it('默认只显示已有反应与来源和 + 按钮，选择器点开才展开', async () => {
    const wrapper = mount(MessageReactions, {
      props: {
        msg: message([
          { emoji: '👍', by: 'muse-63rw', agent_id: 1 },
          { emoji: '👍', by: 'muse-2vmj', agent_id: 2 },
          { emoji: '🎉', by: 'admin', agent_id: null },
        ]),
        agents,
      },
    })
    expect(wrapper.text()).toContain('👍')
    expect(wrapper.text()).toContain('阿枢、星火')
    expect(wrapper.text()).toContain('admin')
    expect(wrapper.find('[role="menu"]').exists()).toBe(false)

    await wrapper.get('[aria-label="添加表情"]').trigger('click')
    expect(wrapper.find('[role="menu"]').exists()).toBe(true)
    expect(wrapper.findAll('[role="menuitem"]').length).toBeGreaterThan(8)
    wrapper.unmount()
  })

  it('兼容旧字符串格式显示', () => {
    const wrapper = mount(MessageReactions, { props: { msg: message(['👍', '❤️']), agents } })
    expect(wrapper.text()).toContain('👍')
    expect(wrapper.text()).toContain('❤️')
    wrapper.unmount()
  })

  it('admin 对任意消息（含自己的）加表情走新接口并显示来源', async () => {
    toggleReaction.mockResolvedValue({
      reactions: [{ emoji: '🔥', by: 'admin', agent_id: null }],
    })
    const wrapper = mount(MessageReactions, { props: { msg: message([], 'human'), agents } })
    await wrapper.get('[aria-label="添加表情"]').trigger('click')
    await wrapper.get('[aria-label="添加回应 🔥"]').trigger('click')
    await flushPromises()
    expect(toggleReaction).toHaveBeenCalledWith(7, 9, '🔥')
    expect(wrapper.text()).toContain('🔥')
    expect(wrapper.text()).toContain('admin')
    expect(wrapper.find('[role="menu"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('再点自己加过的表情取消', async () => {
    toggleReaction.mockResolvedValue({ reactions: [] })
    const wrapper = mount(MessageReactions, {
      props: { msg: message([{ emoji: '👍', by: 'admin', agent_id: null }]), agents },
    })
    const chip = wrapper.findAll('button').find((button) => button.text().includes('👍'))
    expect(chip!.attributes('aria-pressed')).toBe('true')
    await chip!.trigger('click')
    await flushPromises()
    expect(toggleReaction).toHaveBeenCalledWith(7, 9, '👍')
    expect(wrapper.text()).not.toContain('👍')
    wrapper.unmount()
  })

  it('normalize/group 归一化旧数据且多人同表情合并', () => {
    const normalized = normalizeReactions(['👍', { emoji: '👍', by: 'admin' }, { emoji: '' } as never])
    expect(normalized).toHaveLength(2)
    const groups = groupReactions(normalized)
    expect(groups).toHaveLength(1)
    expect(groups[0].byAdmin).toBe(true)
    expect(groups[0].reactions).toHaveLength(2)
  })
})
