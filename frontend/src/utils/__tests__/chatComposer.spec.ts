import { describe, expect, it } from 'vitest'
import { applyMentionSelection, formatAgentOption, mentionCandidatesFor, mentionQuery } from '@/utils/chatComposer'
import type { AgentOut } from '@/types/muse'

function makeAgent(partial: Partial<AgentOut> & { id: number; handle: string; display_name: string }): AgentOut {
  return {
    role: 'worker',
    status: 'idle',
    transport: 'muse_direct',
    capabilities: [],
    persona: '',
    ...partial,
  } as AgentOut
}

describe('chatComposer assignment helpers', () => {
  it('ranks idle coordinator first and unavailable agents last in mention suggestions', () => {
    const members = [
      makeAgent({ id: 1, handle: 'offline1', display_name: '离线号', status: 'offline' }),
      makeAgent({ id: 2, handle: 'busy1', display_name: '忙碌号', status: 'working' }),
      makeAgent({ id: 3, handle: 'worker1', display_name: '空闲研发', status: 'idle', role: 'worker' }),
      makeAgent({ id: 4, handle: 'lead1', display_name: '总管号', status: 'idle', role: 'coordinator' }),
      makeAgent({ id: 5, handle: 'expired1', display_name: '失效号', status: 'auth_expired' }),
    ]
    const list = mentionCandidatesFor(members, '')
    expect(list.map((m) => m.handle)).toEqual(['all', 'lead1', 'worker1', 'busy1', 'expired1', 'offline1'])
    expect(list[1].roleLabel).toBe('总管')
    expect(list[4].unavailable).toBe(true)
    expect(list[5].unavailable).toBe(true)
  })

  it('finds members by Chinese remark name or by handle', () => {
    const members = [
      makeAgent({ id: 1, handle: 'muse-63rw', display_name: '阿枢', role: 'coordinator' }),
      makeAgent({ id: 2, handle: 'muse-26ty', display_name: '阿拓' }),
      makeAgent({ id: 3, handle: 'muse-2vmj', display_name: '星火' }),
    ]
    expect(mentionQuery('@阿枢')).toBe('阿枢')
    expect(mentionQuery('@阿')).toBe('阿')
    expect(mentionQuery('你好 @muse-63rw')).toBe('muse-63rw')
    expect(mentionCandidatesFor(members, mentionQuery('@阿枢')).map((m) => m.handle)).toEqual(['muse-63rw'])
    expect(mentionCandidatesFor(members, mentionQuery('@阿')).map((m) => m.handle)).toEqual(['muse-63rw', 'muse-26ty'])
    expect(mentionCandidatesFor(members, mentionQuery('@muse-63rw')).map((m) => m.handle)).toEqual(['muse-63rw'])
  })

  it('inserts the handle when a member was searched by remark name', () => {
    expect(applyMentionSelection('@阿枢', 'muse-63rw')).toBe('@muse-63rw ')
    expect(applyMentionSelection('你好 @阿', 'muse-63rw')).toBe('你好 @muse-63rw ')
    expect(applyMentionSelection('@muse-63', 'muse-63rw')).toBe('@muse-63rw ')
  })

  it('formats assignee option with role and Chinese status label', () => {
    const coord = makeAgent({ id: 4, handle: 'as1', display_name: '1211', role: 'coordinator', status: 'idle' })
    const expired = makeAgent({ id: 5, handle: 'muse', display_name: '1', role: 'worker', status: 'auth_expired' })
    expect(formatAgentOption(coord)).toBe('@as1 (1211 · 总管 · 空闲)')
    expect(formatAgentOption(expired)).toBe('@muse (1 · 成员 · 凭据失效)')
  })
})
