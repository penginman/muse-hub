import { createPinia } from 'pinia'
import { flushPromises, mount } from '@vue/test-utils'
import { afterAll, beforeAll, describe, expect, it, vi } from 'vitest'
import LoginView from '@/views/LoginView.vue'
import { setLocale } from '@/i18n'

vi.mock('@/api/auth', () => ({
  authApi: {
    loginOptions: vi.fn(async () => ({ passwordless: false })),
    login: vi.fn(),
    passwordlessLogin: vi.fn(),
  },
}))

describe('LoginView expired session notice', () => {
  beforeAll(() => setLocale('en-US'))
  afterAll(() => setLocale('zh-CN'))

  it('shows the expired notice and clears the session flag', async () => {
    sessionStorage.setItem('muse-auth-notice', 'expired')
    const wrapper = mount(LoginView, { global: { plugins: [createPinia()] } })
    await flushPromises()
    expect(wrapper.text()).toContain('Your session has expired. Please sign in again.')
    expect(sessionStorage.getItem('muse-auth-notice')).toBeNull()
    wrapper.unmount()
  })
})
