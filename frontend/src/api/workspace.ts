import { apiRequest, getStoredToken } from './client'
import type {
  VmFileEntry,
} from '@/types/muse'

export const workspaceApi = {
  readFiles: (agentId: number) =>
    apiRequest<{ agent_id: number; files: Record<string, string> }>(`/api/agents/${agentId}/workspace-files`),
  writeFiles: (agentId: number, files: Record<string, string>) =>
    apiRequest<{ agent_id: number; files: string[] }>(`/api/agents/${agentId}/workspace-files`, {
      method: 'PUT',
      body: JSON.stringify({ files }),
    }),
  burnPersona: (agentId: number, body: { label: string; role: string; tagline?: string; prompt: string; backup_before_burn?: boolean; vibe?: string; write_team_rules?: boolean }) =>
    apiRequest<{ agent_id: number; written_files: string[]; backups?: string[]; persona_synced_at: string }>(`/api/agents/${agentId}/burn-persona`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  syncUserProfile: (
    content: string,
    options?: { target_file?: 'USER.md' | 'AGENTS.md'; backup_before_burn?: boolean; agent_ids?: number[] },
  ) =>
    apiRequest<{ target_file?: string; synced_agent_ids: number[]; failed: number[]; backups?: Array<{ agent_id: number; path: string }> }>(
      '/api/agents/sync-user-profile',
      { method: 'POST', body: JSON.stringify({ content, ...(options || {}) }) },
    ),
  listVmFiles: (agentId: number, subdir = 'your_files') =>
    apiRequest<{ agent_id: number; subdir: string; files: VmFileEntry[] }>(
      `/api/agents/${agentId}/vm-files?subdir=${encodeURIComponent(subdir)}`,
    ),
  downloadVmFileUrl: (agentId: number, path: string) => {
    const token = getStoredToken()
    const q = new URLSearchParams({ path })
    if (token) q.set('token', token)
    return `/api/agents/${agentId}/vm-files/download?${q.toString()}`
  },
  exportVmPathUrl: (agentId: number, path: string) => {
    const token = getStoredToken()
    const q = new URLSearchParams({ path })
    if (token) q.set('token', token)
    return `/api/agents/${agentId}/vm-files/export?${q.toString()}`
  },
  uploadVmFile: (agentId: number, file: File, subdir = 'your_files') => {
    const form = new FormData()
    form.append('file', file)
    form.append('subdir', subdir)
    return apiRequest<{ ok: boolean; path: string; name: string; size: number }>(
      `/api/agents/${agentId}/vm-files/upload`,
      { method: 'POST', body: form },
    )
  },
  deleteVmFile: (agentId: number, path: string) =>
    apiRequest<{ agent_id: number; deleted: boolean }>(
      `/api/agents/${agentId}/vm-files?path=${encodeURIComponent(path)}`,
      { method: 'DELETE' },
    ),
}
