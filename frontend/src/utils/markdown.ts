export interface MarkdownBlock {
  kind: 'text' | 'code'
  lang?: string
  content: string
  html?: string
}

function escapeHtml(raw: string): string {
  return raw
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
}

function renderInline(line: string, mentionNames?: Record<string, string>): string {
  let out = escapeHtml(line)
  // Inline code first so mentions/stars inside code are untouched
  const codeSlots: string[] = []
  out = out.replace(/`([^`\n]+)`/g, (_m, code: string) => {
    const idx = codeSlots.push(
      `<code class="px-1.5 py-0.5 rounded bg-[#EEF1F7] text-[#C7254E] font-mono text-[12px]">${code}</code>`,
    ) - 1
    return `\u0000CODE${idx}\u0000`
  })
  // \@handle is an escaped mention: display as @handle, never highlight/trigger.
  const escapedSlots: string[] = []
  out = out.replace(/\\(@[a-zA-Z0-9][a-zA-Z0-9_-]*)/g, (_m, mention: string) => {
    const idx = escapedSlots.push(mention) - 1
    return `\u0000ESC${idx}\u0000`
  })
  out = out.replace(/\*\*([^*\n]+)\*\*/g, '<strong class="font-semibold text-[#111827]">$1</strong>')
  out = out.replace(/(^|[^*])\*([^*\n]+)\*/g, '$1<em>$2</em>')
  out = out.replace(
    /\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g,
    '<a href="$2" target="_blank" rel="noopener noreferrer" class="text-[#18181B] underline hover:opacity-80">$1</a>',
  )
  out = out.replace(
    /(^|[\s(])(https?:\/\/[^\s<)]+)/g,
    '$1<a href="$2" target="_blank" rel="noopener noreferrer" class="text-[#18181B] underline hover:opacity-80 break-all">$2</a>',
  )
  // @admin is the human owner: amber chip, distinct from blue agent mentions.
  out = out.replace(
    /(^|[\s，。、：（(])(@admin)(?![a-zA-Z0-9_-])/g,
    '$1<span class="mention-admin inline-block px-1.5 py-0 rounded font-semibold text-[13px]">$2</span>',
  )
  out = out.replace(
    /(^|[\s，。、：（(])(@[a-zA-Z0-9][a-zA-Z0-9_-]*)/g,
    (_m, prefix: string, mention: string) => {
      // Show the remark/display name (@星火) instead of the raw unique handle
      // (@muse-2vmj); the handle stays in the title for disambiguation.
      const displayName = mentionNames?.[mention.slice(1)]
      const label = displayName ? `@${escapeHtml(displayName)}` : mention
      const title = displayName ? ` title="${mention}"` : ''
      return `${prefix}<span class="inline-block px-1.5 py-0 rounded bg-[#E1EAFF] text-[#245BDB] font-medium text-[13px]"${title}>${label}</span>`
    },
  )
  out = out.replace(/\u0000ESC(\d+)\u0000/g, (_m, i: string) => escapedSlots[Number(i)] || '')
  out = out.replace(/\u0000CODE(\d+)\u0000/g, (_m, i: string) => codeSlots[Number(i)] || '')
  return out
}

function renderTextSegment(segment: string, mentionNames?: Record<string, string>): string {
  const lines = segment.split('\n')
  return lines
    .map((line) => {
      if (/^###\s+/.test(line)) return `<div class="font-semibold text-[14px] text-[#18181B] mt-1.5">${renderInline(line.slice(4), mentionNames)}</div>`
      if (/^##\s+/.test(line)) return `<div class="font-semibold text-[15px] text-[#18181B] mt-1.5">${renderInline(line.slice(3), mentionNames)}</div>`
      if (/^[-*]\s+/.test(line)) return `<div class="pl-3 relative before:content-['•'] before:absolute before:left-0 before:text-[#18181B]">${renderInline(line.slice(2), mentionNames)}</div>`
      if (/^\d+\.\s+/.test(line)) return `<div class="pl-1">${renderInline(line, mentionNames)}</div>`
      if (!line.trim()) return '<div class="h-1.5"></div>'
      return `<div>${renderInline(line, mentionNames)}</div>`
    })
    .join('')
}

const parseCache = new Map<string, MarkdownBlock[]>()
const PARSE_CACHE_LIMIT = 300

export function parseMarkdownBlocks(
  raw: string,
  options: { cache?: boolean; mentionNames?: Record<string, string> } = {},
): MarkdownBlock[] {
  // Typing-effect intermediate slices pass cache:false so partial strings
  // never occupy (or flush) the cache meant for complete messages.
  if (options.cache === false) return parseMarkdownBlocksUncached(raw, options.mentionNames)
  // Mention labels depend on the handle->display-name map, so it is part of
  // the cache key; a renamed agent must not keep rendering the old label.
  const namesKey = options.mentionNames
    ? Object.entries(options.mentionNames).sort().map(([h, n]) => `${h}=${n}`).join(',')
    : ''
  const cacheKey = namesKey ? `${namesKey}\u0000${raw}` : raw
  const cached = parseCache.get(cacheKey)
  if (cached) return cached
  const blocks = parseMarkdownBlocksUncached(raw, options.mentionNames)
  if (parseCache.size >= PARSE_CACHE_LIMIT) parseCache.clear()
  parseCache.set(cacheKey, blocks)
  return blocks
}

function parseMarkdownBlocksUncached(raw: string, mentionNames?: Record<string, string>): MarkdownBlock[] {
  const text = (raw || '').replace(/\r\n/g, '\n').replace(/\[\[hatch_[a-zA-Z0-9_.:-]+\]\]/g, '').trim()
  const blocks: MarkdownBlock[] = []
  const fenceRe = /```([a-zA-Z0-9_-]*)\n([\s\S]*?)```/g
  let last = 0
  let match: RegExpExecArray | null
  while ((match = fenceRe.exec(text)) !== null) {
    if (match.index > last) {
      const pre = text.slice(last, match.index).trim()
      if (pre) blocks.push({ kind: 'text', content: pre, html: renderTextSegment(pre, mentionNames) })
    }
    blocks.push({ kind: 'code', lang: match[1] || 'text', content: match[2].replace(/\n$/, '') })
    last = fenceRe.lastIndex
  }
  const tail = text.slice(last).trim()
  if (tail || blocks.length === 0) {
    blocks.push({ kind: 'text', content: tail, html: renderTextSegment(tail, mentionNames) })
  }
  return blocks
}

const ADMIN_MENTION_RE = /(^|[\s，。、：（(])@admin(?![a-zA-Z0-9_-])/

/** True when the message text mentions the human admin (outside code fences). */
export function hasAdminMention(content: string): boolean {
  const withoutCode = (content || '')
    .replace(/```[\s\S]*?```/g, ' ')
    .replace(/`[^`\n]+`/g, ' ')
    .replace(/\\@[a-zA-Z0-9][a-zA-Z0-9_-]*/g, ' ')
  return ADMIN_MENTION_RE.test(withoutCode)
}
