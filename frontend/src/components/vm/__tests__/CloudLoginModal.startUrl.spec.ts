import { flushPromises, shallowMount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { cloudLoginApi } from '@/api/cloud-login'
import CloudLoginModal from '@/components/vm/CloudLoginModal.vue'
import { setLocale, t } from '@/i18n'

const agent = { id: 7, handle: 'muse1', display_name: 'Muse' }
const credentialUrl =
  'https://agent.meta.ai/connect/browser-credentials#page_url=https%3A%2F%2Fconsole.example.com%2Flogin'

function mountCredentialModal() {
  vi.spyOn(cloudLoginApi, 'start').mockResolvedValue(
    { active: true, status: 'streaming', vnc_url: 'https://vnc.example/live' } as never,
  )
  vi.spyOn(cloudLoginApi, 'status').mockResolvedValue(
    { active: true, status: 'streaming', vnc_url: 'https://vnc.example/live' } as never,
  )
  return shallowMount(CloudLoginModal, {
    props: { agent: agent as never, mode: 'browse', startUrl: credentialUrl },
  })
}

describe('CloudLoginModal startUrl', () => {
  afterEach(() => {
    setLocale('zh-CN')
    vi.restoreAllMocks()
  })

  it('passes startUrl to cloudLoginApi.start', async () => {
    const start = vi.spyOn(cloudLoginApi, 'start').mockResolvedValue({ active: true, status: 'starting' } as never)
    vi.spyOn(cloudLoginApi, 'status').mockResolvedValue({ active: true, status: 'starting' } as never)
    shallowMount(CloudLoginModal, {
      props: { agent: agent as never, mode: 'browse', startUrl: 'https://agent.meta.ai/connect/browser-credentials#x' },
    })
    await flushPromises()
    expect(start).toHaveBeenCalledWith(7, 'browse', false, 'https://agent.meta.ai/connect/browser-credentials#x')
  })

  it('restarts when startUrl changes', async () => {
    const start = vi.spyOn(cloudLoginApi, 'start').mockResolvedValue({ active: true, status: 'starting' } as never)
    vi.spyOn(cloudLoginApi, 'status').mockResolvedValue({ active: true, status: 'starting' } as never)
    const wrapper = shallowMount(CloudLoginModal, {
      props: { agent: agent as never, mode: 'browse', startUrl: 'https://one.example/x' },
    })
    await flushPromises()
    await wrapper.setProps({ startUrl: 'https://two.example/y' })
    await flushPromises()
    expect(start).toHaveBeenLastCalledWith(7, 'browse', false, 'https://two.example/y')
  })

  it('shows the credential target host in the title and toggles input masking', async () => {
    const wrapper = mountCredentialModal()
    await flushPromises()
    expect(wrapper.find('h2').text()).toContain(t('vm.0239', { host: 'console.example.com' }))
    expect(wrapper.find('input').attributes('type')).toBe('text')

    await wrapper.find(`button[aria-label="${t('vm.0240')}"]`).trigger('click')
    expect(wrapper.find('input').attributes('type')).toBe('password')

    await wrapper.find(`button[aria-label="${t('vm.0241')}"]`).trigger('click')
    expect(wrapper.find('input').attributes('type')).toBe('text')
  })

  it('shows the English credential title', async () => {
    setLocale('en-US')
    const wrapper = mountCredentialModal()
    await flushPromises()
    expect(wrapper.find('h2').text()).toContain(t('vm.0239', { host: 'console.example.com' }))
    expect(wrapper.find('h2').text()).toContain('Secure Login · console.example.com')
  })
})
