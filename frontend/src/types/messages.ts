export interface MessageChoiceWidget {
  id?: string | null
  options: string[]
  selected?: string | null
}
export interface MessageAttachment {
  file_id: string
  url: string
  filename: string
  mime: string
  kind: 'image' | 'video' | 'audio' | 'file'
  size: number
  source?: 'vm_direct'
}
export interface SecretReceiptMeta {
  target_agent_id: number
  target_handle: string
  label: string
  masked_account?: string | null
}
export interface MetaPresentationCard {
  id?: string | null
  kind?: string | null
  title?: string | null
  subtitle?: string | null
  url?: string | null
  status?: string | null
}
export interface MessageReaction {
  emoji: string
  by?: string | null
  agent_id?: number | null
}
export interface MessageMeta {
  choices?: MessageChoiceWidget[]
  attachments?: MessageAttachment[]
  secret_receipt?: SecretReceiptMeta
  card?: MetaPresentationCard | null
  retry_message_id?: number
  failed_agent_id?: number
  proactive_push?: boolean
  native_message_id?: string
  muse_session_id?: string
  reactions?: Array<string | MessageReaction>
}
export interface MessageOut {
  id: number
  channel_id: number
  thread_id: number | null
  sender_type: 'human' | 'agent' | 'system'
  sender_id: number | null
  sender_name: string
  msg_type: 'chat' | 'task_card' | 'progress' | 'approval' | 'system' | 'secret_receipt'
  content: string
  mentions: string[]
  task_id: number | null
  hop_count: number
  created_at: string
  meta?: MessageMeta
}
