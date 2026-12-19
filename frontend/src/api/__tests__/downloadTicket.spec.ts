import { beforeEach, describe, expect, it, vi } from 'vitest'

const { createTicket } = vi.hoisted(() => ({ createTicket: vi.fn() }))
vi.mock('@/api/auth', () => ({ authApi: { createTicket } }))

import {
  appendTicket,
  downloadTicket,
  ensureDownloadTicket,
  refreshDownloadTicket,
  resetDownloadTicket,
  withDownloadTicket,
} from '@/api/downloadTicket'

describe('downloadTicket 短时票据', () => {
  beforeEach(() => {
    resetDownloadTicket()
    createTicket.mockReset()
    createTicket.mockResolvedValue({ ticket: 'tkt-1', purpose: 'download', expires_in_seconds: 60 })
  })

  it('内部媒体 URL 用 ticket 签名且不带完整 token，外部 URL 不动', async () => {
    await ensureDownloadTicket()
    expect(createTicket).toHaveBeenCalledWith('download')
    expect(withDownloadTicket('/api/media/abc.png')).toBe('/api/media/abc.png?ticket=tkt-1')
    expect(withDownloadTicket('/api/agents/3/vm-files/download?path=a%2Fb.txt'))
      .toBe('/api/agents/3/vm-files/download?path=a%2Fb.txt&ticket=tkt-1')
    expect(withDownloadTicket('https://example.com/x.png?token=keep')).toBe('https://example.com/x.png?token=keep')
    expect(withDownloadTicket('/api/media/abc.png?ticket=backend-issued')).toBe('/api/media/abc.png?ticket=backend-issued')
  })

  it('旧 token 参数被剥掉并换成 ticket', () => {
    expect(appendTicket('/api/media/a.png?token=secret&v=2', 'tkt-9')).toBe('/api/media/a.png?v=2&ticket=tkt-9')
    expect(appendTicket('/api/media/a.png?token=secret', '')).toBe('/api/media/a.png')
  })

  it('缓存复用不重复请求，过期后重新获取，失败不回退 token', async () => {
    await ensureDownloadTicket()
    await ensureDownloadTicket()
    expect(createTicket).toHaveBeenCalledTimes(1)

    createTicket.mockResolvedValueOnce({ ticket: 'tkt-2', purpose: 'download', expires_in_seconds: 60 })
    await refreshDownloadTicket()
    expect(downloadTicket.value).toBe('tkt-2')
    expect(createTicket).toHaveBeenCalledTimes(2)

    resetDownloadTicket()
    createTicket.mockRejectedValueOnce(new Error('down'))
    expect(await ensureDownloadTicket()).toBe('')
    expect(withDownloadTicket('/api/media/a.png')).not.toContain('token=')
  })

  it('无票据时 withDownloadTicket 触发获取，票据到达后签名', async () => {
    const unsigned = withDownloadTicket('/api/media/a.png')
    expect(unsigned).toBe('/api/media/a.png')
    await vi.waitFor(() => expect(downloadTicket.value).toBe('tkt-1'))
    expect(withDownloadTicket('/api/media/a.png')).toBe('/api/media/a.png?ticket=tkt-1')
  })
})
