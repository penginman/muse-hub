import { apiRequest } from './client'
import type {
  CloudLoginStatusOut,
} from '@/types/muse'

export const cloudLoginApi = {
  start: (agentId: number, mode: 'login' | 'browse' = 'login', resetProfile = false, startUrl?: string) =>
    apiRequest<CloudLoginStatusOut>(
      `/api/agents/${agentId}/cloud-login/start?mode=${mode}&reset_profile=${resetProfile ? 'true' : 'false'}${startUrl ? `&url=${encodeURIComponent(startUrl)}` : ''}`,
      { method: 'POST' },
    ),
  status: (agentId: number) =>
    apiRequest<CloudLoginStatusOut>(`/api/agents/${agentId}/cloud-login/status`),
  stop: (agentId: number) =>
    apiRequest<CloudLoginStatusOut>(`/api/agents/${agentId}/cloud-login/stop`, { method: 'POST' }),
  refresh: (agentId: number) =>
    apiRequest<{ ok: boolean; agent_id: number }>(`/api/agents/${agentId}/cloud-login/refresh`, { method: 'POST' }),
  typeText: (agentId: number, text: string, pressEnter = false) =>
    apiRequest<{ ok: boolean }>(`/api/agents/${agentId}/cloud-login/type`, {
      method: 'POST',
      body: JSON.stringify({ text, press_enter: pressEnter }),
    }),
}
