export interface ChannelMemberOut {
  id: number
  agent_id: number
  handle: string
  display_name: string
  auto_reply: boolean
  channel_role?: string
  custom_avatar_url?: string | null
  joined_at: string
}
export interface ChannelOut {
  id: number
  slug: string
  name: string
  topic: string
  channel_type: 'group' | 'dm'
  dm_agent_id: number | null
  default_agent_id?: number | null
  is_muted: boolean
  max_hops: number
  created_at: string
  members: ChannelMemberOut[]
}

export interface SharedWorkspaceFile {
  name: string
  content: string
  updated_at: string | null
}

export interface SharedWorkspaceSync {
  status: string
  last_synced_at: string | null
  error: string | null
}

export interface SharedWorkspaceOut {
  files: SharedWorkspaceFile[]
  sync: SharedWorkspaceSync
}

export interface ThreadOut {
  id: number
  channel_id: number
  root_message_id: number | null
  task_id: number | null
  title: string
  status: 'open' | 'resolved' | 'archived'
  created_by: string
  created_at: string
  updated_at: string
  message_count: number
}
