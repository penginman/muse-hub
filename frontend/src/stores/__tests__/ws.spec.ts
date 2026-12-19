import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

const { createTicket } = vi.hoisted(() => ({ createTicket: vi.fn() }))
vi.mock('@/api/auth', () => ({ authApi: { createTicket } }))

import { useWsStore } from '@/stores/ws'

class FakeWebSocket {
  static instances: FakeWebSocket[] = []
  static CONNECTING = 0
  static OPEN = 1
  readyState = 0
  onopen: (() => void) | null = null
  onmessage: ((evt: { data: string }) => void) | null = null
  onclose: ((evt: { code: number }) => void) | null = null
  constructor(public url: string) {
    FakeWebSocket.instances.push(this)
  }
  send() {}
  close() { this.readyState = 3 }
}

describe('ws store 短时票据', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    FakeWebSocket.instances = []
    vi.stubGlobal('WebSocket', FakeWebSocket)
  })
  afterEach(() => {
    vi.unstubAllGlobals()
    vi.useRealTimers()
  })

  it('WS URL 只带 ticket，不带完整 token', async () => {
    createTicket.mockResolvedValue({ ticket: 'ws-tkt', purpose: 'ws', expires_in_seconds: 60 })
    const ws = useWsStore()
    await ws.connect('secret-access-token')
    expect(FakeWebSocket.instances).toHaveLength(1)
    expect(FakeWebSocket.instances[0].url).toContain('ticket=ws-tkt')
    expect(FakeWebSocket.instances[0].url).not.toContain('secret-access-token')
    expect(FakeWebSocket.instances[0].url).not.toContain('token=')
    ws.disconnect()
  })

  it('票据接口失败时不回退 token，退避重试后连上', async () => {
    vi.useFakeTimers()
    createTicket
      .mockRejectedValueOnce(new Error('down'))
      .mockResolvedValueOnce({ ticket: 'ws-tkt-2', purpose: 'ws', expires_in_seconds: 60 })
    const ws = useWsStore()
    await ws.connect('secret-access-token')
    expect(FakeWebSocket.instances).toHaveLength(0)

    await vi.advanceTimersByTimeAsync(1100)
    expect(createTicket).toHaveBeenCalledTimes(2)
    expect(FakeWebSocket.instances).toHaveLength(1)
    expect(FakeWebSocket.instances[0].url).toContain('ticket=ws-tkt-2')
    expect(FakeWebSocket.instances[0].url).not.toContain('secret-access-token')
    ws.disconnect()
  })
})
