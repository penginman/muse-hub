export interface OverviewAgentsSummaryOut {
  total: number
  online: number
  working: number
  auth_expired: number
  low_quota: number
}
export interface OverviewQuotaSummaryOut {
  average_remaining_percent: number | null
  total_topup_balance: number
  checked_count: number
}
export interface OverviewTasksSummaryOut {
  pending: number
  running: number
  waiting_human: number
  rejected?: number
  done_today: number
  failed_today: number
}
export interface OverviewTaskOut {
  id: number
  channel_id: number
  channel_name: string
  title: string
  status: 'pending' | 'running' | 'waiting_human' | 'rejected' | 'done' | 'failed' | 'cancelled'
  priority: 'low' | 'normal' | 'high' | 'urgent'
  progress: number
  assignee_agent_id: number | null
  assignee_handle: string | null
  current_step: string | null
  updated_at: string
}
export interface OverviewJobOut {
  id: number
  channel_id: number
  title: string
  target_agent_id: number | null
  next_run_at: string | null
  last_status: 'ok' | 'error' | null
  last_error: string | null
}
export type OverviewAlertKind = 'auth_expired' | 'stalled' | 'job_error' | 'low_quota'
export interface OverviewAlertOut {
  kind: OverviewAlertKind
  severity: 'high' | 'medium'
  title: string
  detail: string
  agent_id: number | null
  channel_id: number | null
}
export interface OverviewOut {
  agents_summary: OverviewAgentsSummaryOut
  quota_summary: OverviewQuotaSummaryOut
  tasks_summary: OverviewTasksSummaryOut
  pending_approvals_count: number
  active_tasks: OverviewTaskOut[]
  upcoming_jobs: OverviewJobOut[]
  alerts: OverviewAlertOut[]
}
