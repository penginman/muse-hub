import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import ConnectionBanner from '@/components/chat/ConnectionBanner.vue'

describe('ConnectionBanner', () => {
  it('open 且无断线提示时不渲染', () => {
    const w = mount(ConnectionBanner, { props: { state: 'open', reconnecting: false } })
    expect(w.find('[role="status"]').exists()).toBe(false)
  })

  it('offline 显示离线文案与立即重连按钮，点击 emit reconnect', async () => {
    const w = mount(ConnectionBanner, { props: { state: 'offline', reconnecting: false } })
    expect(w.text()).toContain('网络已断开')
    await w.find('button').trigger('click')
    expect(w.emitted('reconnect')).toHaveLength(1)
  })

  it('resyncing 显示补齐文案且无重连按钮', () => {
    const w = mount(ConnectionBanner, { props: { state: 'resyncing', reconnecting: false } })
    expect(w.text()).toContain('补齐断线期间的消息')
    expect(w.find('button').exists()).toBe(false)
  })

  it('有待发送离线消息时即使已连接也显示待发数', () => {
    const w = mount(ConnectionBanner, { props: { state: 'open', reconnecting: false, pendingCount: 3 } })
    expect(w.text()).toContain('3 条消息待发送')
  })

  it('延迟断线提示显示自动重连文案', () => {
    const w = mount(ConnectionBanner, { props: { state: 'reconnecting', reconnecting: true } })
    expect(w.text()).toContain('正在自动重连')
    expect(w.find('button').exists()).toBe(true)
  })
})
