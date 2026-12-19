import { t as i18nText } from '@/i18n'
import type { AgentOut } from '@/types/muse'

export type SlashCommand = {
  cmd: string
  label: string
  desc: string
  action: 'discuss' | 'task' | 'secret' | 'clear' | 'mute'
}

export function slashCommands(): SlashCommand[] {
  return [
  { cmd: '/discuss', label: i18nText("common.10447"), desc: i18nText("common.10448"), action: 'discuss' },
  { cmd: '/task', label: i18nText("common.10449"), desc: i18nText("common.10450"), action: 'task' },
  { cmd: '/secret', label: i18nText("common.10451"), desc: i18nText("common.10452"), action: 'secret' },
  { cmd: '/clear', label: i18nText("common.10453"), desc: i18nText("common.10454"), action: 'clear' },
  { cmd: '/mute', label: i18nText("common.10455"), desc: i18nText("common.10456"), action: 'mute' },
  ]
}

export type MentionCandidate = {
  handle: string
  display_name: string
  roleLabel?: string
  statusLabel?: string
  dotClass?: string
  unavailable?: boolean
}

type StatusMeta = { label: string; dotClass: string; rank: number; unavailable?: boolean }

function statusMeta(): Record<string, StatusMeta> {
  return {
    idle: { label: i18nText("agents.0785"), dotClass: 'bg-[#10B981]', rank: 0 },
    thinking: { label: i18nText("tasks.0038"), dotClass: 'bg-[#3370FF]', rank: 1 },
    working: { label: i18nText("agents.0053"), dotClass: 'bg-[#3370FF]', rank: 2 },
    discussing: { label: i18nText("tasks.0040"), dotClass: 'bg-[#3370FF]', rank: 2 },
    waiting_human: { label: i18nText("agents.0395"), dotClass: 'bg-[#F59E0B]', rank: 3 },
    auth_expired: { label: i18nText("tasks.0187"), dotClass: 'bg-[#EF4444]', rank: 4, unavailable: true },
    offline: { label: i18nText("agents.0056"), dotClass: 'bg-[#A1A1AA]', rank: 5, unavailable: true },
    pending_handshake: { label: i18nText("layout.0043"), dotClass: 'bg-[#A1A1AA]', rank: 5, unavailable: true },
  }
}

export function agentRoleLabel(role?: string | null): string {
  const key = (role || '').trim().toLowerCase()
  if (key === 'coordinator') return i18nText("chat.0124")
  if (key === 'worker' || !key) return i18nText("chat.0135")
  return role!.trim()
}

export function agentStatusMeta(status?: string | null) {
  return statusMeta()[(status || '').trim()] ?? { label: status || i18nText("agents.0831"), dotClass: 'bg-[#A1A1AA]', rank: 4 }
}

export function sortAgentsForAssignment(agents: AgentOut[]): AgentOut[] {
  return [...agents].sort((a, b) => {
    const rankDiff = agentStatusMeta(a.status).rank - agentStatusMeta(b.status).rank
    if (rankDiff !== 0) return rankDiff
    const coordDiff = Number((b.role || '').toLowerCase() === 'coordinator') - Number((a.role || '').toLowerCase() === 'coordinator')
    if (coordDiff !== 0) return coordDiff
    return a.id - b.id
  })
}

export function formatAgentOption(agent: AgentOut): string {
  const role = agentRoleLabel(agent.role)
  const status = agentStatusMeta(agent.status).label
  return `@${agent.handle} (${agent.display_name} · ${role} · ${status})`
}

// Mention queries may be typed by remark name (e.g. Chinese) or by handle,
// so accept Unicode letters/numbers in addition to handle characters.
const MENTION_QUERY_RE = /(?:^|\s)@([\p{L}\p{N}_-]*)$/u

export function mentionQuery(value: string): string | null {
  const matched = value.match(MENTION_QUERY_RE)
  return matched ? matched[1].toLowerCase() : null
}

export function applyMentionSelection(value: string, handle: string): string {
  // Selection always inserts the handle, even when searched by remark name,
  // so backend mention routing is unchanged.
  return value.replace(/(^|\s)@([\p{L}\p{N}_-]*)$/u, `$1@${handle} `)
}

export function mentionCandidatesFor(members: AgentOut[], query: string | null): MentionCandidate[] {
  if (query === null) return []
  const normalizedQuery = query.toLowerCase()
  const sorted = sortAgentsForAssignment(members).map((agent) => {
    const meta = agentStatusMeta(agent.status)
    return {
      handle: agent.handle,
      display_name: agent.display_name,
      roleLabel: agentRoleLabel(agent.role),
      statusLabel: meta.label,
      dotClass: meta.dotClass,
      unavailable: Boolean(meta.unavailable),
    }
  })
  const allEntry: MentionCandidate = { handle: 'all', display_name: i18nText("common.10457"), roleLabel: i18nText("common.10458"), dotClass: 'bg-[#18181B]' }
  return [allEntry, ...sorted]
    .filter((member) =>
      member.handle.toLowerCase().includes(normalizedQuery)
      || member.display_name.toLowerCase().includes(normalizedQuery)
      || (member.roleLabel || '').toLowerCase().includes(normalizedQuery),
    )
    .slice(0, 8)
}

export function slashQuery(value: string): string | null {
  const matched = value.match(/^\/([a-z]*)$/i)
  return matched ? matched[1].toLowerCase() : null
}

export function slashCandidatesFor(query: string | null): SlashCommand[] {
  const search = query ?? ''
  return slashCommands().filter((item) => item.cmd.slice(1).startsWith(search) || item.label.includes(search))
}

const AVATAR_TONES = [
  'bg-[#ECEEF2] text-[#27272A] dark:bg-[#24262E] dark:text-[#E4E4E7]',
  'bg-[#EBF2EE] text-[#1F4A37] dark:bg-[#1C2A24] dark:text-[#A7F3D0]',
  'bg-[#F3EFE9] text-[#614223] dark:bg-[#2B241C] dark:text-[#FDE68A]',
  'bg-[#EFECF6] text-[#433075] dark:bg-[#252033] dark:text-[#DDD6FE]',
  'bg-[#EAF0F6] text-[#1D3E63] dark:bg-[#1C2533] dark:text-[#BFDBFE]',
]

export function avatarTone(seed: number): string {
  return AVATAR_TONES[seed % AVATAR_TONES.length]
}

export function statusDotClass(status: AgentOut['status']): string {
  if (status === 'working' || status === 'thinking' || status === 'discussing') return 'bg-[#2563EB] breathe'
  if (status === 'waiting_human') return 'bg-[#F59E0B] breathe'
  if (status === 'auth_expired') return 'bg-[#EF4444] breathe'
  if (status === 'idle') return 'bg-[#10B981]'
  return 'bg-[#D4D4D8]'
}

export function alertTag(a: AgentOut): string {
  if (a.status === 'auth_expired') return i18nText("layout.0042")
  if (a.status === 'pending_handshake') return i18nText("layout.0043")
  if (a.transport === 'muse_direct' && a.approval_policy === 'yolo') return 'YOLO'
  return ''
}

export function statusLabel(a: AgentOut): string {
  if (a.status === 'offline') return i18nText("agents.0056")
  if (a.status === 'auth_expired') return i18nText("layout.0044")
  if (a.status === 'pending_handshake') return i18nText("layout.0045")
  if (a.status === 'idle') return i18nText("layout.0046")
  return agentStatusMeta(a.status).label
}
