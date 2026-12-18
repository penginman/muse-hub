import { apiRequest, getStoredToken } from './client'
import type {
  ChannelMemberOut,
  ChannelOut,
  ContextBundleOut,
  ContextItemOut,
  LiveRunItemOut,
  MessageOut,
  MessageReaction,
  PageData,
  SharedWorkspaceOut,
  ThreadOut,
} from '@/types/muse'

export const channelApi = {
  list: (page = 1, pageSize = 100) =>
    apiRequest<PageData<ChannelOut>>(`/api/channels?page=${page}&page_size=${pageSize}`),
  create: (body: { slug: string; name: string; topic?: string; max_hops?: number }) =>
    apiRequest<ChannelOut>('/api/channels', { method: 'POST', body: JSON.stringify(body) }),
  update: (channelId: number, body: { name?: string; topic?: string; max_hops?: number; default_agent_id?: number | null }) =>
    apiRequest<ChannelOut>(`/api/channels/${channelId}`, { method: 'PATCH', body: JSON.stringify(body) }),
  remove: (channelId: number) =>
    apiRequest<{ id: number; deleted: boolean }>(`/api/channels/${channelId}`, { method: 'DELETE' }),
  clearMessages: (channelId: number, keepPinnedContext = true) =>
    apiRequest<{ cleared: number }>(`/api/channels/${channelId}/clear-messages`, {
      method: 'POST',
      body: JSON.stringify({ keep_pinned_context: keepPinnedContext }),
    }),
  getOrCreateDm: (agentId: number) =>
    apiRequest<ChannelOut>(`/api/channels/dm/${agentId}`, { method: 'POST' }),
  addMember: (channelId: number, agentId: number, autoReply = true) =>
    apiRequest<ChannelMemberOut>(`/api/channels/${channelId}/members`, {
      method: 'POST',
      body: JSON.stringify({ agent_id: agentId, auto_reply: autoReply }),
    }),
  updateMember: (channelId: number, agentId: number, autoReply: boolean, channelRole?: string) =>
    apiRequest<ChannelMemberOut>(`/api/channels/${channelId}/members/${agentId}`, {
      method: 'PATCH',
      body: JSON.stringify({ auto_reply: autoReply, ...(channelRole ? { channel_role: channelRole } : {}) }),
    }),
  listThreads: (channelId: number) =>
    apiRequest<PageData<ThreadOut>>(`/api/channels/${channelId}/threads`),
  createThread: (channelId: number, body: { title?: string; root_message_id?: number; task_id?: number }) =>
    apiRequest<ThreadOut>(`/api/channels/${channelId}/threads`, {
      method: 'POST', body: JSON.stringify(body),
    }),
  updateThread: (channelId: number, threadId: number, body: { title?: string; status?: string; task_id?: number }) =>
    apiRequest<ThreadOut>(`/api/channels/${channelId}/threads/${threadId}`, {
      method: 'PATCH', body: JSON.stringify(body),
    }),
  listThreadMessages: (channelId: number, threadId: number) =>
    apiRequest<PageData<MessageOut>>(
      `/api/channels/${channelId}/messages?page=1&page_size=100&thread_id=${threadId}`),
  postThreadMessage: (channelId: number, threadId: number, content: string) =>
    apiRequest<MessageOut>(`/api/channels/${channelId}/messages`, {
      method: 'POST', body: JSON.stringify({ content, thread_id: threadId }),
    }),
  removeMember: (channelId: number, agentId: number) =>
    apiRequest<{ id: number }>(`/api/channels/${channelId}/members/${agentId}`, { method: 'DELETE' }),
  setMute: (channelId: number, muted: boolean) =>
    apiRequest<ChannelOut & { cancelled_runs: number }>(`/api/channels/${channelId}/mute`, {
      method: 'POST',
      body: JSON.stringify({ muted }),
    }),
  stopGenerating: (channelId: number, agentId?: number) =>
    apiRequest<{ channel_id: number; cancelled_run_ids: number[] }>(`/api/channels/${channelId}/stop-generating`, {
      method: 'POST',
      body: JSON.stringify(agentId ? { agent_id: agentId } : {}),
    }),
  listMessages: (channelId: number, page = 1, pageSize = 100, afterId?: number, beforeId?: number) => {
    const q = new URLSearchParams({ page: String(page), page_size: String(pageSize) })
    if (afterId) q.set('after_id', String(afterId))
    if (beforeId) q.set('before_id', String(beforeId))
    return apiRequest<PageData<MessageOut>>(`/api/channels/${channelId}/messages?${q.toString()}`)
  },
  exportUrl: (channelId: number) => {
    const token = getStoredToken()
    const q = new URLSearchParams({ format: 'markdown' })
    if (token) q.set('token', token)
    return `/api/channels/${channelId}/export?${q.toString()}`
  },
  postMessage: (
    channelId: number,
    content: string,
    dispatchMode: 'chat' | 'discuss' | 'task' = 'chat',
    attachmentIds: string[] = [],
  ) =>
    apiRequest<MessageOut>(`/api/channels/${channelId}/messages`, {
      method: 'POST',
      body: JSON.stringify({
        content,
        dispatch_mode: dispatchMode,
        ...(attachmentIds.length ? { attachment_ids: attachmentIds } : {}),
      }),
    }),
  retryMessage: (channelId: number, messageId: number, agentId?: number) =>
    apiRequest<{ triggered_agent_ids: number[] }>(`/api/channels/${channelId}/messages/${messageId}/retry`, {
      method: 'POST',
      body: JSON.stringify(agentId ? { agent_id: agentId } : {}),
    }),
  secretDispatch: (
    channelId: number,
    body: { target_agent_id: number; label: string; account?: string; secret: string; note?: string },
  ) =>
    apiRequest<MessageOut>(`/api/channels/${channelId}/secret-dispatch`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  getContext: (channelId: number) => apiRequest<ContextBundleOut>(`/api/channels/${channelId}/context`),
  pinContext: (channelId: number, content: string, kind: 'decision' | 'fact' = 'decision') =>
    apiRequest<ContextItemOut>(`/api/channels/${channelId}/context`, {
      method: 'POST',
      body: JSON.stringify({ content, kind, trust: 'high', pinned: true }),
    }),
  deleteContext: (channelId: number, itemId: number) =>
    apiRequest<{ id: number; deleted: boolean }>(`/api/channels/${channelId}/context/${itemId}`, {
      method: 'DELETE',
    }),
  updateContext: (channelId: number, itemId: number, body: { content?: string; kind?: 'decision' | 'fact' }) =>
    apiRequest<ContextItemOut>(`/api/channels/${channelId}/context/${itemId}`, {
      method: 'PATCH',
      body: JSON.stringify(body),
    }),
  summarizeContext: (channelId: number) =>
    apiRequest<ContextItemOut>(`/api/channels/${channelId}/context/summarize`, { method: 'POST', body: '{}' }),
  contextHistory: (channelId: number) =>
    apiRequest<{ items: ContextItemOut[]; total: number }>(`/api/channels/${channelId}/context/history`),
  burnMemory: (
    channelId: number,
    body: { item_ids: number[]; include_summary: boolean; agent_ids: number[]; target_file?: 'MEMORY.md' | 'USER.md'; backup_before_burn?: boolean },
  ) =>
    apiRequest<{ target_file: string; item_count: number; burned_agent_ids: number[]; failed: number[]; backups?: Array<{ agent_id: number; path: string }> }>(
      `/api/channels/${channelId}/context/burn-memory`,
      { method: 'POST', body: JSON.stringify(body) },
    ),
  sharedWorkspace: (channelId: number) =>
    apiRequest<SharedWorkspaceOut>(`/api/channels/${channelId}/shared-workspace`),
  liveStatus: (channelId: number) =>
    apiRequest<{ channel_id: number; items: LiveRunItemOut[]; total: number }>(`/api/channels/${channelId}/live-status`),
  toggleReaction: (channelId: number, messageId: number, emoji: string) =>
    apiRequest<MessageOut | { reactions?: Array<string | MessageReaction> }>(
      `/api/channels/${channelId}/messages/${messageId}/reactions`,
      { method: 'POST', body: JSON.stringify({ emoji }) },
    ),
}
