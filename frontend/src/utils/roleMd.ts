import type { RolePreset } from '@/constants/rolePresets'

export const ROLE_MD_SCHEMA = 'muse.role/v1'

export function roleMdFilename(preset: Pick<RolePreset, 'key'>): string {
  return `${preset.key}.role.md`
}

export function roleToMarkdown(preset: RolePreset): string {
  const frontmatter = [
    `schema: ${ROLE_MD_SCHEMA}`,
    `key: ${JSON.stringify(preset.key)}`,
    `label: ${JSON.stringify(preset.label)}`,
    `role: ${JSON.stringify(preset.role)}`,
    `default_name: ${JSON.stringify(preset.defaultName ?? '')}`,
    `tagline: ${JSON.stringify(preset.tagline ?? '')}`,
    `tags: ${JSON.stringify(preset.tags ?? [])}`,
    `accent: ${JSON.stringify(preset.accent ?? '#7c5cff')}`,
  ]
  return ['---', ...frontmatter, '---', '', preset.prompt ?? ''].join('\n') + '\n'
}

export function downloadRoleMarkdown(preset: RolePreset): void {
  const blob = new Blob([roleToMarkdown(preset)], { type: 'text/markdown;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = roleMdFilename(preset)
  link.click()
  URL.revokeObjectURL(url)
}
