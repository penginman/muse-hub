import { describe, expect, it } from 'vitest'
import type { RolePreset } from '@/constants/rolePresets'
import { roleMdFilename, roleToMarkdown } from '@/utils/roleMd'

const preset: RolePreset = {
  key: 'reviewer',
  label: '代码评审官',
  role: 'worker',
  defaultName: 'Reviewer',
  tagline: '专注发现回归问题',
  tags: ['review', 'code'],
  accent: '#123456',
  prompt: '你负责审查改动。',
}

describe('roleToMarkdown', () => {
  it('writes a portable muse.role/v1 frontmatter and prompt body', () => {
    const markdown = roleToMarkdown(preset)
    expect(markdown.startsWith('---\nschema: muse.role/v1\n')).toBe(true)
    expect(markdown).toContain('key: "reviewer"')
    expect(markdown).toContain('tags: ["review","code"]')
    expect(markdown.endsWith('---\n\n你负责审查改动。\n')).toBe(true)
    expect(roleMdFilename(preset)).toBe('reviewer.role.md')
  })

  it('quotes labels so colons do not break the frontmatter', () => {
    expect(roleToMarkdown({ ...preset, label: 'A: B' })).toContain('label: "A: B"')
  })
})
