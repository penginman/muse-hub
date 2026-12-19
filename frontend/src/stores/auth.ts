import { defineStore } from 'pinia'
import { ref } from 'vue'
import { authApi } from '@/api/auth'
import { getStoredToken, setStoredToken, setUnauthorizedHandler } from '@/api/client'
import { clearAgentAvatarCache } from '@/composables/useAgentAvatars'
import type { UserOut } from '@/types/muse'

export const useAuthStore = defineStore('auth', () => {
  const token = ref<string>(getStoredToken())
  const user = ref<UserOut | null>(null)
  const initialized = ref(false)

  function logout() {
    token.value = ''
    user.value = null
    setStoredToken('')
  }

  setUnauthorizedHandler(() => {
    sessionStorage.setItem('muse-auth-notice', 'expired')
    clearAgentAvatarCache()
    logout()
  })

  async function restore() {
    if (!token.value) {
      initialized.value = true
      return
    }
    try {
      user.value = await authApi.me()
    } catch {
      logout()
    } finally {
      initialized.value = true
    }
  }

  async function login(username: string, password: string) {
    const data = await authApi.login(username, password)
    token.value = data.access_token
    user.value = data.user
    setStoredToken(data.access_token)
  }

  async function passwordlessLogin() {
    const data = await authApi.passwordlessLogin()
    token.value = data.access_token
    user.value = data.user
    setStoredToken(data.access_token)
  }

  return { token, user, initialized, restore, login, passwordlessLogin, logout }
})
