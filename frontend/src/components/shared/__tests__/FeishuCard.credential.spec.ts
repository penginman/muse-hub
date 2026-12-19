import { describe, expect, it, vi } from 'vitest'
import { shallowMount } from '@vue/test-utils'

import { t } from '@/i18n'
import FeishuCard from '@/components/shared/FeishuCard.vue'

const actionUrl = 'https://agent.meta.ai/connect/browser-credentials#page_url=https%3A%2F%2Fconsole.example.com%2Flogin'

function makeInteraction() {
  return {
    id: 41,
    agent_id: 7,
    kind: 'external_action',
    status: 'pending',
    title: '安全登录卡 · Secure Store',
    description: 'Sign in',
    action_url: actionUrl,
  }
}

describe('FeishuCard credential card', () => {
  it('shows the target host and emits openCloud instead of window.open', async () => {
    const open = vi.spyOn(window, 'open').mockImplementation(() => null)
    const wrapper = shallowMount(FeishuCard, { props: { interaction: makeInteraction() as never } })
    expect(wrapper.text()).toContain('console.example.com')

    const button = wrapper.findAll('button').find((item) => item.text().includes(t('common.10473')))
    expect(button).toBeTruthy()
    await button!.trigger('click')
    expect(wrapper.emitted('openCloud')).toEqual([[{ agentId: 7, url: actionUrl }]])
    expect(open).not.toHaveBeenCalled()
    open.mockRestore()
  })

  it('shows both continue and dismiss buttons and emits reject on dismiss', async () => {
    const wrapper = shallowMount(FeishuCard, { props: { interaction: makeInteraction() as never } })
    const labels = wrapper.findAll('button').map((item) => item.text())
    expect(labels).toContain(t('common.0026'))
    expect(labels).toContain(t('common.10475'))

    const dismiss = wrapper.findAll('button').find((item) => item.text() === t('common.10475'))
    await dismiss!.trigger('click')
    expect(wrapper.emitted('respond')?.[0]?.[0]).toMatchObject({ id: 41, action: 'reject' })
  })

  it('renders an expired receipt in neutral gray instead of green', () => {
    const expired = { ...makeInteraction(), status: 'expired' }
    const wrapper = shallowMount(FeishuCard, { props: { interaction: expired as never } })
    const receipt = wrapper
      .findAll('div')
      .find((item) => item.classes().includes('rounded-lg') && item.classes().includes('px-2.5'))
    expect(receipt).toBeTruthy()
    expect(receipt!.classes()).toContain('bg-[#F4F4F5]')
    expect(receipt!.classes()).toContain('text-[#52525B]')
    expect(receipt!.classes()).not.toContain('bg-[#E8F8E5]')
    expect(wrapper.text()).toContain(t('common.0014'))
  })
})

describe('FeishuCard task waiting_human label', () => {
  const baseTask = { id: 29, title: '小项前端', status: 'waiting_human', priority: 'normal', progress: 100, instruction: '', current_step: null }
  it('auto review shows 待审查, human acceptance keeps 待验收', () => {
    const auto = shallowMount(FeishuCard, { props: { task: { ...baseTask, review_mode: 'auto' } as never } })
    expect(auto.text()).toContain('待审查')
    expect(auto.text()).not.toContain('等待批示')
    const human = shallowMount(FeishuCard, { props: { task: { ...baseTask, review_mode: 'human' } as never } })
    expect(human.text()).toContain('待验收')
  })
})
