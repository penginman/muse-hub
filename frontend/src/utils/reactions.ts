import type { MessageReaction } from '@/types/muse'

/** Normalize legacy string reactions and the structured {emoji, by, agent_id} form. */
export function normalizeReactions(
  raw: Array<string | MessageReaction> | undefined | null,
): MessageReaction[] {
  if (!Array.isArray(raw)) return []
  const out: MessageReaction[] = []
  for (const item of raw) {
    if (typeof item === 'string') {
      if (item) out.push({ emoji: item })
    } else if (item && typeof item.emoji === 'string' && item.emoji) {
      out.push({ emoji: item.emoji, by: item.by ?? null, agent_id: item.agent_id ?? null })
    }
  }
  return out
}

export interface ReactionGroup {
  emoji: string
  reactions: MessageReaction[]
  byAdmin: boolean
}

/** Group by emoji, preserving first-seen order; same emoji from several people stays one chip. */
export function groupReactions(reactions: MessageReaction[]): ReactionGroup[] {
  const groups = new Map<string, ReactionGroup>()
  for (const reaction of reactions) {
    let group = groups.get(reaction.emoji)
    if (!group) {
      group = { emoji: reaction.emoji, reactions: [], byAdmin: false }
      groups.set(reaction.emoji, group)
    }
    group.reactions.push(reaction)
    if (reaction.by === 'admin') group.byAdmin = true
  }
  return [...groups.values()]
}
