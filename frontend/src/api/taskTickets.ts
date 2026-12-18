import { apiRequest } from './client'

/**
 * Task-ticket API contract (aligned with backend):
 *   GET    /api/channels/{channel_id}/task-tickets
 *   POST   /api/channels/{channel_id}/task-tickets            {title, assignee_agent_id, detail}
 *   GET    /api/channels/{channel_id}/task-tickets/{id}
 *   POST   /api/channels/{channel_id}/task-tickets/{id}/cancel
 *   POST   /api/channels/{channel_id}/task-tickets/{id}/review {action: 'approve'|'reject', note}
 */
export const taskTicketApi = {
  list: (channelId: number) =>
    apiRequest<unknown>(`/api/channels/${channelId}/task-tickets`),
  create: (channelId: number, body: { title: string; assignee_agent_id: number | null; detail: string }) =>
    apiRequest<unknown>(`/api/channels/${channelId}/task-tickets`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  detail: (channelId: number, ticketId: number) =>
    apiRequest<unknown>(`/api/channels/${channelId}/task-tickets/${ticketId}`),
  cancel: (channelId: number, ticketId: number) =>
    apiRequest<unknown>(`/api/channels/${channelId}/task-tickets/${ticketId}/cancel`, { method: 'POST' }),
  review: (channelId: number, ticketId: number, body: { action: 'approve' | 'reject'; note: string }) =>
    apiRequest<unknown>(`/api/channels/${channelId}/task-tickets/${ticketId}/review`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),
}
