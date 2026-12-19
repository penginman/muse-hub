import type { AgentRunOut } from './runs'

export interface TaskEventOut {
  id: number
  task_id: number
  event_type:
    | 'created'
    | 'assigned'
    | 'claimed'
    | 'status_changed'
    | 'blocked_by_dependency'
    | 'dependency_unblocked'
    | 'reviewed_approved'
    | 'reviewed_rejected'
    | 'result_sanitized'
  actor: string
  detail: Record<string, unknown>
  created_at: string
}
export interface TaskArtifact {
  name: string
  url: string
  kind: string
}
export interface TaskReviewInput {
  action: 'approve' | 'reject'
  note?: string | null
  assignee_agent_id?: number | null
}
export interface TaskOut {
  id: number
  channel_id: number
  thread_id?: number | null
  source_message_id?: number | null
  parent_task_id: number | null
  depends_on_task_id: number | null
  title: string
  instruction: string
  expected_output: string | null
  acceptance_criteria: string[]
  required_tags: string[]
  assignee_agent_id: number | null
  status: 'pending' | 'running' | 'waiting_human' | 'rejected' | 'done' | 'failed' | 'cancelled'
  priority: 'low' | 'normal' | 'high' | 'urgent'
  progress: number
  current_step: string | null
  result_summary: string | null
  error_detail: string | null
  lease_expires_at: string | null
  review_mode: 'auto' | 'human'
  review_note: string | null
  artifacts: TaskArtifact[]
  checkpoint?: { summary?: string; saved_at?: string }
  attempt_count?: number
  created_by: string
  created_at: string
  updated_at: string
  agent_runs?: AgentRunOut[]
  events?: TaskEventOut[]
}
export interface DispatchCandidateOut {
  agent_id: number
  handle: string
  display_name: string
  role: string
  transport: string
  status: string
  eligible: boolean
  score: number
  matched_tags: string[]
  queued_runs: number
  quota_percent_used: number | null
  quota_remaining_percent: number | null
  quota_status: string | null
  quota_topup_balance: number | null
  quota_state: string
  quota_stale: boolean
  reasons: string[]
}
export interface DispatchPreviewOut {
  channel_id: number
  required_tags: string[]
  recommended_agent_id: number | null
  candidates: DispatchCandidateOut[]
}
export interface SchedulerTaskBriefOut {
  id: number
  title: string
  priority: string
  required_tags: string[]
  assignee_agent_id: number | null
  depends_on_task_id: number | null
  blocked_by: SchedulerBlockerOut[]
}
export interface SchedulerBlockerOut {
  id: number
  title: string
  status: string
  depth: number
}
export interface SchedulerPlanOut {
  channel_id: number
  counts: Record<string, number>
  next_task: SchedulerTaskBriefOut | null
  ready: SchedulerTaskBriefOut[]
  blocked: SchedulerTaskBriefOut[]
  recommended_agent_id: number | null
  candidates: DispatchCandidateOut[]
  hint: string
}
export interface SchedulerChannelSummaryOut {
  channel_id: number
  channel_name: string
  channel_type: string
  counts: Record<string, number>
  next_task: SchedulerTaskBriefOut | null
  recommended_agent_id: number | null
  hint: string
}
export interface SchedulerOverviewOut {
  total_ready: number
  total_blocked: number
  total_waiting_review: number
  channels: SchedulerChannelSummaryOut[]
}
export interface MuseNativeTaskOut {
  job_id: string
  title: string
  schedule_key: string
  mode: string
  enabled: boolean
  next_run_at_utc: number | null
  timezone: string
  pausable: boolean
  agent_id: number
  agent_handle: string
  agent_name: string
}
export interface ScheduledJobOut {
  id: number
  channel_id: number
  target_agent_id: number | null
  destination_type?: 'main' | 'dm' | 'group'
  destination_channel_id?: number | null
  title: string
  prompt: string
  schedule_type: 'once' | 'interval' | 'daily'
  run_at: string | null
  interval_seconds: number | null
  daily_time: string | null
  timezone: string
  enabled: boolean
  next_run_at: string | null
  last_run_at: string | null
  last_status: 'ok' | 'error' | null
  last_error?: string | null
  created_at: string
}

export interface PlaybookStep {
  title: string
  instruction: string
  required_tags: string[]
  review_mode: 'auto' | 'human'
}
export interface PlaybookOut {
  id: number
  name: string
  description: string
  icon: string
  builtin: boolean
  steps: PlaybookStep[]
  created_by: string
  created_at: string
}
export interface PlaybookCreateInput {
  name: string
  description?: string
  icon?: string
  steps: PlaybookStep[]
}
export interface PlaybookLaunchInput {
  channel_id: number
  topic: string
}
