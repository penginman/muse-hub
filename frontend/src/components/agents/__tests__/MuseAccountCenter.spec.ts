import { describe, expect, it } from 'vitest'
import { shallowMount } from '@vue/test-utils'
import MuseAccountCenter from '@/components/agents/MuseAccountCenter.vue'
import type { AgentOut } from '@/types/muse'

const accounts = [
  { id: 1, display_name: 'Muse 一号', handle: 'muse-one', transport: 'muse_direct', has_muse_cookie: true, status: 'idle' },
  { id: 2, display_name: 'Hosted', handle: 'hosted', transport: 'hosted', has_muse_cookie: false, status: 'idle' },
] as AgentOut[]

describe('MuseAccountCenter', () => {
  it('只列出直连 Muse 账号并保留重连入口', async () => {
    const wrapper = shallowMount(MuseAccountCenter, { props: { open: true, agents: accounts } })
    expect(wrapper.findAll('[data-testid="muse-account-row"]')).toHaveLength(1)
    expect(wrapper.text()).toContain('@muse-one')
    expect(wrapper.text()).not.toContain('@hosted')
    expect(wrapper.get('[data-testid="muse-login-email-link"]').attributes('href')).toBe('https://accountscenter.meta.com/')

    const buttons = wrapper.get('[data-testid="muse-account-row"]').findAll('button')
    await buttons[buttons.length - 1].trigger('click')
    expect(wrapper.emitted('cloudLogin')?.[0]?.[0]).toMatchObject({ id: 1, handle: 'muse-one' })
  })
})
