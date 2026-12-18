import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import SoulToolsBar from '@/components/vm/SoulToolsBar.vue'
import type { AgentOut } from '@/types/muse'

const hubctlStatus = vi.fn()

vi.mock('@/api/fleetMemory', () => ({
  fleetMemoryApi: { consolidate: vi.fn(), reindex: vi.fn() },
}))
vi.mock('@/api/workspace', () => ({
  workspaceApi: { readFiles: vi.fn(async () => ({ files: {} })) },
}))
vi.mock('@/api/workspaceExt', () => ({
  buildLineDiff: () => [],
  renderMarkdownLite: (source: string) => source,
  workspaceExtApi: {
    hubctlStatus: (...args: unknown[]) => hubctlStatus(...args),
    repairHubctl: vi.fn(),
  },
}))

describe('SoulToolsBar', () => {
  beforeEach(() => {
    hubctlStatus.mockReset()
    hubctlStatus.mockResolvedValue({ installed: true, agents_md_has_hubctl: true })
  })

  it('第一期隐藏 hubctl 健康/修复按钮且不发起健康检查', async () => {
    const agent = { id: 3, handle: 'muse-2vmj', display_name: '星火' } as AgentOut
    const wrapper = mount(SoulToolsBar, { props: { agent } })
    await flushPromises()
    expect(wrapper.text()).not.toContain('hubctl')
    expect(hubctlStatus).not.toHaveBeenCalled()
    wrapper.unmount()
  })
})
