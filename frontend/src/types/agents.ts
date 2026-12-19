export type AgentTransport =
  | 'hosted'
  | 'muse_direct'
  | 'external_mcp'
  | 'external_poll'
  | 'external_ws'
export type AgentStatus =
  | 'pending_handshake'
  | 'idle'
  | 'thinking'
  | 'working'
  | 'discussing'
  | 'waiting_human'
  | 'auth_expired'
  | 'offline'
export interface AgentOut {
  id: number
  handle: string
  display_name: string
  role: string
  system_prompt: string
  transport: AgentTransport
  model_id: string | null
  llm_base_url?: string | null
  has_llm_api_key?: boolean
  capabilities: string[]
  status: AgentStatus
  has_muse_cookie: boolean
  muse_proxy_url: string | null
  muse_session_id: string | null
  session_mode?: 'side_chat' | 'main' | 'custom'
  proactive_target?: 'dm' | 'general' | 'selected' | 'off'
  proactive_channel_id?: number | null
  persona_synced_at?: string | null
  quota_percent_used?: number | null
  quota_status?: string | null
  quota_topup_balance?: number | null
  quota_resets_at?: number | null
  quota_checked_at?: string | null
  approval_policy: 'manual' | 'yolo'
  handshaked_at: string | null
  custom_avatar_url?: string | null
  current_task_id: number | null
  current_run_id?: number | null
  current_step: string | null
  progress: number
  last_heartbeat_at: string | null
  created_at: string
}
export interface AgentCreated extends AgentOut {
  agent_token: string
  bootstrap_snippet: string
  bootstrap_prompt: string
}
export interface AgentTokenOut {
  agent_id: number
  agent_token: string
  token_type: string
  bootstrap_prompt: string
}
export interface LlmTestRequest {
  llm_base_url: string
  llm_api_key?: string | null
  model_id: string
  agent_id?: number | null
}
export interface LlmTestOut {
  ok: boolean
  latency_ms: number
  reply_preview: string
  error: string | null
}
export interface AgentMuseQuotaOut {
  agent_id: number
  subscription_type: string | null
  tier_id: string | null
  tier_name: string | null
  is_paid: boolean
  percent_used: number | null
  resets_at: number | null
  quota_status: string | null
  status_subtitle: string | null
  usage_row_label: string | null
  usage_row_value_label: string | null
  topup_balance: number | null
  topup_total: number | null
  topup_row_label: string | null
  topup_row_value_label: string | null
  entry_point_cta_label: string | null
}
export interface AgentMuseQuotaRowOut {
  agent_id: number
  handle: string
  display_name: string
  ok: boolean
  error_code: string | null
  quota: AgentMuseQuotaOut | null
}
export interface AgentMuseInviteRewardOut {
  title: string | null
  body: string | null
}
export interface AgentMuseInviteOut {
  agent_id: number
  invite_state: string | null
  code: string | null
  invite_link: string | null
  max_uses: number | null
  use_count: number | null
  uses_remaining: number | null
  share_text: string | null
  story_share_text: string | null
  can_share_to_story: boolean
  has_redeemed_invite_code: boolean
  title: string | null
  subtitle: string | null
  reward: AgentMuseInviteRewardOut | null
}
export interface AgentMuseInviteRowOut {
  agent_id: number
  handle: string
  display_name: string
  ok: boolean
  error_code: string | null
  invite: AgentMuseInviteOut | null
}
export interface AgentHealthResultOut {
  agent_id: number
  handle: string
  ok: boolean
  latency_ms: number
  status: string
  error: string | null
  refreshed?: boolean
}
export interface MetaSessionItem {
  session_id: string
  title: string
  snippet: string
  is_primary: boolean
  updated_at_ms: number
}
