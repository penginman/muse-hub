export function isCredentialCardUrl(url?: string | null): boolean {
  return typeof url === 'string' && url.includes('browser-credentials')
}

export function extractCredentialTargetHost(url?: string | null): string {
  if (!url) return ''
  try {
    const parsed = new URL(url)
    const hash = parsed.hash.replace(/^#/, '')
    const pageUrl = new URLSearchParams(hash).get('page_url')
      || parsed.searchParams.get('page_url')
    if (!pageUrl) return ''
    const target = new URL(pageUrl)
    return target.protocol === 'http:' || target.protocol === 'https:' ? target.hostname : ''
  } catch {
    return ''
  }
}
