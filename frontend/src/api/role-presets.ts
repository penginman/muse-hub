import { apiRequest } from './client'
import type {
  PageData,
  RolePresetOut,
} from '@/types/muse'

export const rolePresetApi = {
  list: () => apiRequest<PageData<RolePresetOut>>('/api/role-presets?page=1&page_size=100'),
  create: (body: Record<string, unknown>) =>
    apiRequest<RolePresetOut>('/api/role-presets', { method: 'POST', body: JSON.stringify(body) }),
  importMd: (markdown: string) =>
    apiRequest<RolePresetOut>('/api/role-presets/import', { method: 'POST', body: JSON.stringify({ markdown }) }),
  apply: (body: Record<string, unknown>) =>
    apiRequest<{ applied_agent_ids: number[]; count: number }>('/api/role-presets/apply', {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  update: (id: number, body: Record<string, unknown>) =>
    apiRequest<RolePresetOut>(`/api/role-presets/${id}`, { method: 'PUT', body: JSON.stringify(body) }),
  remove: (id: number) => apiRequest<{ id: number; deleted: boolean }>(`/api/role-presets/${id}`, { method: 'DELETE' }),
}
