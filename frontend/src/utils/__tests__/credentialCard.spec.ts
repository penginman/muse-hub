import { describe, expect, it } from 'vitest'

import { extractCredentialTargetHost, isCredentialCardUrl } from '@/utils/credentialCard'


describe('credentialCard helpers', () => {
  it('detects credential-card links', () => {
    expect(isCredentialCardUrl('https://agent.meta.ai/connect/browser-credentials#page_url=x')).toBe(true)
    expect(isCredentialCardUrl('https://example.com/settings')).toBe(false)
    expect(isCredentialCardUrl(null)).toBe(false)
  })

  it('extracts the target host from the hash page_url', () => {
    const url = 'https://agent.meta.ai/connect/browser-credentials#page_url=https%3A%2F%2Fconsole.example.com%2Flogin'
    expect(extractCredentialTargetHost(url)).toBe('console.example.com')
  })

  it('falls back to query page_url and handles missing or invalid values', () => {
    expect(extractCredentialTargetHost('https://agent.meta.ai/connect/browser-credentials?page_url=https%3A%2F%2Fexample.org%2F')).toBe('example.org')
    expect(extractCredentialTargetHost('https://agent.meta.ai/connect/browser-credentials#other=1')).toBe('')
    expect(extractCredentialTargetHost('not a url')).toBe('')
    expect(extractCredentialTargetHost('https://agent.meta.ai/connect/browser-credentials#page_url=javascript%3Aalert(1)')).toBe('')
  })
})
