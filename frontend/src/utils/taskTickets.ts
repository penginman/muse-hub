import type { TaskOut } from '@/types/muse'

export type TicketStatus = 'todo' | 'in_progress' | 'in_review' | 'done' | 'rejected' | 'cancelled'

export interface TaskTicket {
  id: number
  channelId: number | null
  title: string
  detail: string
  result: string
  reviewNote: string
  assigneeAgentId: number | null
  assigneeHandle: string
  status: TicketStatus
  sourceMessageId: number | null
  updatedAt: string
  createdAt: string
}

/**
 * Adapter for the task-ticket API. Field names follow the agreed contract
 * ({id, title, detail, result, review_note, assignee_agent_id/handle, status,
 * source_message_id, updated_at}); legacy task-table names (instruction,
 * result_summary, pending/running/waiting_human) are accepted as aliases so a
 * small backend naming difference does not break the panel.
 */
const STATUS_ALIASES: Record<string, TicketStatus> = {
  todo: 'todo', pending: 'todo', open: 'todo',
  in_progress: 'in_progress', running: 'in_progress', doing: 'in_progress',
  in_review: 'in_review', waiting_human: 'in_review', review: 'in_review', submitted: 'in_review',
  done: 'done', completed: 'done', approved: 'done', closed: 'done',
  rejected: 'rejected', returned: 'rejected', failed: 'rejected',
  cancelled: 'cancelled', canceled: 'cancelled',
}

export function normalizeTicketStatus(raw: unknown): TicketStatus {
  return STATUS_ALIASES[String(raw ?? '').toLowerCase()] ?? 'todo'
}

type RawTicket = Record<string, unknown>

function text(value: unknown): string {
  return typeof value === 'string' ? value : ''
}
function num(value: unknown): number | null {
  const parsed = typeof value === 'number' ? value : Number(value)
  return Number.isFinite(parsed) && parsed > 0 ? parsed : null
}

export function normalizeTicket(raw: RawTicket): TaskTicket {
  return {
    id: num(raw.id) ?? 0,
    channelId: num(raw.channel_id),
    title: text(raw.title) || `#${raw.id ?? ''}`,
    detail: text(raw.detail) || text(raw.instruction) || text(raw.description),
    result: text(raw.result) || text(raw.result_summary),
    reviewNote: text(raw.review_note) || text(raw.review_comment),
    assigneeAgentId: num(raw.assignee_agent_id),
    assigneeHandle: text(raw.assignee_handle).replace(/^@/, ''),
    status: normalizeTicketStatus(raw.status),
    sourceMessageId: num(raw.source_message_id) ?? num(raw.card_message_id) ?? num(raw.message_id),
    updatedAt: text(raw.updated_at) || text(raw.created_at),
    createdAt: text(raw.created_at),
  }
}

export function normalizeTicketList(payload: unknown): TaskTicket[] {
  const items = Array.isArray(payload)
    ? payload
    : Array.isArray((payload as RawTicket)?.items)
      ? ((payload as RawTicket).items as unknown[])
      : []
  return items
    .filter((item): item is RawTicket => Boolean(item) && typeof item === 'object')
    .map(normalizeTicket)
    .filter((ticket) => ticket.id > 0)
}

/** Fallback view over the legacy task list when the ticket API is unavailable. */
export function ticketsFromLegacyTasks(tasks: TaskOut[]): TaskTicket[] {
  return tasks.map((task) => normalizeTicket(task as unknown as RawTicket))
}

export const TICKET_GROUP_ORDER: TicketStatus[] = ['in_progress', 'in_review', 'todo', 'rejected']
export const ARCHIVED_STATUSES: TicketStatus[] = ['done', 'cancelled']

export function groupTickets(tickets: TaskTicket[]): Array<{ status: TicketStatus; items: TaskTicket[] }> {
  const byUpdatedDesc = (a: TaskTicket, b: TaskTicket) => b.updatedAt.localeCompare(a.updatedAt)
  return TICKET_GROUP_ORDER
    .map((status) => ({ status, items: tickets.filter((t) => t.status === status).sort(byUpdatedDesc) }))
    .filter((group) => group.items.length > 0)
}

export function archivedTickets(tickets: TaskTicket[]): TaskTicket[] {
  return tickets
    .filter((t) => ARCHIVED_STATUSES.includes(t.status))
    .sort((a, b) => b.updatedAt.localeCompare(a.updatedAt))
}
