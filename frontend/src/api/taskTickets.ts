import { apiRequest } from './client'

/**
 * Task-ticket API (backend contract, aligned with agent/atuo/task-ticket):
 *   GET  /api/channels/{channel_id}/tickets?status=   -> {items:[ticket]}
 *   POST /api/channels/{channel_id}/tickets           {title, detail, assignee_agent_id}
 *   GET  /api/channels/{channel_id}/tickets/{id}
 *   POST /api/channels/{channel_id}/tickets/{id}/cancel|close|reject  {note}
 * Ticket: {id, channel_id, title, detail, result, review_note, status,
 *          assignee_agent_id, assignee_handle, source_message_id, ...}
 */
export const taskTicketApi = {
  list: (channelId: number) =>
    apiRequest<unknown>(`/api/channels/${channelId}/tickets`),
  create: (channelId: number, body: { title: string; assignee_agent_id: number | null; detail: string }) =>
    apiRequest<unknown>(`/api/channels/${channelId}/tickets`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  detail: (channelId: number, ticketId: number) =>
    apiRequest<unknown>(`/api/channels/${channelId}/tickets/${ticketId}`),
  cancel: (channelId: number, ticketId: number, note = '') =>
    apiRequest<unknown>(`/api/channels/${channelId}/tickets/${ticketId}/cancel`, {
      method: 'POST',
      body: JSON.stringify({ note }),
    }),
  close: (channelId: number, ticketId: number, note = '') =>
    apiRequest<unknown>(`/api/channels/${channelId}/tickets/${ticketId}/close`, {
      method: 'POST',
      body: JSON.stringify({ note }),
    }),
  reject: (channelId: number, ticketId: number, note = '') =>
    apiRequest<unknown>(`/api/channels/${channelId}/tickets/${ticketId}/reject`, {
      method: 'POST',
      body: JSON.stringify({ note }),
    }),
}
