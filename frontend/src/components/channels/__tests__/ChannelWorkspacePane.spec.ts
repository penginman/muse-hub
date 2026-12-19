import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import ChannelWorkspacePane from '@/components/channels/ChannelWorkspacePane.vue'

const sharedWorkspace = vi.fn()

vi.mock('@/api/channels', () => ({
  channelApi: {
    sharedWorkspace: (...args: unknown[]) => sharedWorkspace(...args),
  },
}))

const payload = (sync: { status: string; last_synced_at: string | null; error: string | null }) => ({
  files: [
    { name: 'README.md', content: '# 频道说明', updated_at: '2026-12-18T01:00:00Z' },
    { name: 'RULES.md', content: '# 项目规则\n- 只在本频道适用', updated_at: '2026-12-18T01:02:00Z' },
    { name: 'MEMORY.md', content: '- 已确认的结论', updated_at: '2026-12-18T01:05:00Z' },
    { name: 'STATUS.md', content: '进行中', updated_at: null },
    { name: 'decisions.md', content: '', updated_at: null },
  ],
  sync,
})

describe('ChannelWorkspacePane 共享工作区', () => {
  beforeEach(() => {
    sharedWorkspace.mockReset()
  })

  it('列出五个文件（含项目规则 RULES.md）、显示同步状态，并可切换查看内容', async () => {
    sharedWorkspace.mockResolvedValue(payload({
      status: 'ok',
      last_synced_at: '2026-12-18T01:10:00Z',
      error: null,
    }))
    const wrapper = mount(ChannelWorkspacePane, { props: { channelId: 7 } })
    await flushPromises()

    expect(sharedWorkspace).toHaveBeenCalledWith(7)
    for (const name of ['README.md', 'RULES.md', 'MEMORY.md', 'STATUS.md', 'decisions.md']) {
      expect(wrapper.text()).toContain(name)
    }
    expect(wrapper.text()).toContain('记忆文件')
    expect(wrapper.text()).toContain('主管维护')
    expect(wrapper.text()).toContain('只读')
    expect(wrapper.text()).toContain('普通文件')
    expect(wrapper.text()).toContain('暂无附件或产物')
    expect(wrapper.text()).toContain('已同步')
    expect(wrapper.text()).toContain('最后同步')
    expect(wrapper.text()).toContain('# 频道说明')

    expect(wrapper.text()).toContain('项目规则')
    const rulesButton = wrapper.findAll('button').find((button) => button.text().includes('RULES.md'))
    await rulesButton!.trigger('click')
    expect(wrapper.text()).toContain('只在本频道适用')

    const memoryButton = wrapper.findAll('button').find((button) => button.text().includes('MEMORY.md'))
    await memoryButton!.trigger('click')
    expect(wrapper.text()).toContain('- 已确认的结论')
    wrapper.unmount()
  })

  it('同步失败时显示醒目提示和错误原因', async () => {
    sharedWorkspace.mockResolvedValue(payload({
      status: 'error',
      last_synced_at: null,
      error: 'VM 同步超时',
    }))
    const wrapper = mount(ChannelWorkspacePane, { props: { channelId: 7 } })
    await flushPromises()

    const alert = wrapper.get('[role="alert"]')
    expect(alert.text()).toContain('同步失败')
    expect(alert.text()).toContain('VM 同步超时')
    expect(wrapper.text()).toContain('尚未同步')
    wrapper.unmount()
  })

  it('加载失败可重试', async () => {
    sharedWorkspace
      .mockRejectedValueOnce(new Error('network down'))
      .mockResolvedValueOnce(payload({ status: 'ok', last_synced_at: null, error: null }))
    const wrapper = mount(ChannelWorkspacePane, { props: { channelId: 7 } })
    await flushPromises()
    expect(wrapper.text()).toContain('加载共享工作区失败')

    const retry = wrapper.findAll('button').find((button) => button.text().includes('重试'))
    await retry!.trigger('click')
    await flushPromises()
    expect(sharedWorkspace).toHaveBeenCalledTimes(2)
    expect(wrapper.text()).toContain('README.md')
    wrapper.unmount()
  })

  it('普通文件组显示附件，与记忆文件分组区分', async () => {
    sharedWorkspace.mockResolvedValue(payload({ status: 'ok', last_synced_at: null, error: null }))
    const messages = [{
      id: 42, channel_id: 7, thread_id: null, sender_type: 'agent', sender_id: 1,
      sender_name: '星火', msg_type: 'chat', content: '产物', mentions: [], task_id: null,
      hop_count: 0, created_at: '2026-12-18T02:00:00Z',
      meta: { attachments: [{ file_id: 'f1', filename: 'report.pdf', kind: 'file', url: '/api/media/f1', size: 2048 }] },
    }] as never[]
    const wrapper = mount(ChannelWorkspacePane, { props: { channelId: 7, messages } })
    await flushPromises()
    expect(wrapper.text()).toContain('report.pdf')
    expect(wrapper.text()).toContain('星火')
    expect(wrapper.text()).not.toContain('暂无附件或产物')
    wrapper.unmount()
  })
})
