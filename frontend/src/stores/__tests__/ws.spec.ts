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
  sent: string[] = []
  constructor(public url: string) {
    FakeWebSocket.instances.push(this)
  }
  send(data: string) { this.sent.push(data) }
  open() { this.readyState = 1; this.onopen?.() }
  receive(frame: Record<string, unknown>) { this.onmessage?.({ data: JSON.stringify(frame) }) }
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

describe('ws store 广播 seq 游标补齐 (#31)', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    FakeWebSocket.instances = []
    vi.stubGlobal('WebSocket', FakeWebSocket)
    createTicket.mockResolvedValue({ ticket: 'ws-tkt', purpose: 'ws', expires_in_seconds: 60 })
  })
  afterEach(() => {
    vi.unstubAllGlobals()
    vi.useRealTimers()
  })

  async function connectedStore() {
    const ws = useWsStore()
    const events: Array<{ seq?: number }> = []
    ws.onEvent((ev) => events.push(ev))
    ws.subscribe(7)
    await ws.connect('token')
    const sock = FakeWebSocket.instances[0]
    sock.open()
    return { ws, sock, events }
  }

  it('ack 基线游标，事件推进游标且重复 seq 被丢弃', async () => {
    const { ws, sock, events } = await connectedStore()
    expect(JSON.parse(sock.sent[0])).toEqual({ type: 'subscribe', channel_id: 7 })
    sock.receive({ type: 'ack', action: 'subscribe', channel_id: 7, seq: 10, epoch: 'e1' })
    expect(ws.lastSeq(7)).toBe(10)
    sock.receive({ type: 'event', channel_id: 7, seq: 11, epoch: 'e1', event: { kind: 'message.created', payload: {} } })
    sock.receive({ type: 'event', channel_id: 7, seq: 11, epoch: 'e1', event: { kind: 'message.created', payload: {} } })
    expect(events.map((e) => e.seq)).toEqual([11])
    expect(ws.lastSeq(7)).toBe(11)
    ws.disconnect()
  })

  it('重连订阅带 last_seq/epoch 游标', async () => {
    const { ws, sock } = await connectedStore()
    sock.receive({ type: 'ack', action: 'subscribe', channel_id: 7, seq: 3, epoch: 'e1' })
    sock.receive({ type: 'event', channel_id: 7, seq: 4, epoch: 'e1', event: { kind: 'task.updated', payload: {} } })
    ws.subscribe(7)
    expect(JSON.parse(sock.sent[sock.sent.length - 1])).toEqual({
      type: 'subscribe', channel_id: 7, last_seq: 4, epoch: 'e1',
    })
    ws.disconnect()
  })

  it('seq 跳号不乱序应用，带游标重新订阅请求补发', async () => {
    const { ws, sock, events } = await connectedStore()
    sock.receive({ type: 'ack', action: 'subscribe', channel_id: 7, seq: 5, epoch: 'e1' })
    sock.receive({ type: 'event', channel_id: 7, seq: 8, epoch: 'e1', event: { kind: 'message.created', payload: {} } })
    expect(events).toEqual([])
    expect(JSON.parse(sock.sent[sock.sent.length - 1])).toEqual({
      type: 'subscribe', channel_id: 7, last_seq: 5, epoch: 'e1',
    })
    // Server replays 6..8 in order; all apply.
    for (const seq of [6, 7, 8]) {
      sock.receive({ type: 'event', channel_id: 7, seq, epoch: 'e1', event: { kind: 'message.created', payload: {} } })
    }
    expect(events.map((e) => e.seq)).toEqual([6, 7, 8])
    ws.disconnect()
  })

  it('resync_required 采用服务端基线并触发全量对账', async () => {
    const { ws, sock } = await connectedStore()
    const onReconnect = vi.fn()
    ws.onReconnect(onReconnect)
    sock.receive({ type: 'ack', action: 'subscribe', channel_id: 7, seq: 5, epoch: 'e1' })
    sock.receive({ type: 'resync_required', channel_id: 7, seq: 42, epoch: 'e2', oldest_seq: 40 })
    expect(ws.lastSeq(7)).toBe(42)
    expect(onReconnect).toHaveBeenCalledTimes(1)
    ws.subscribe(7)
    expect(JSON.parse(sock.sent[sock.sent.length - 1])).toEqual({
      type: 'subscribe', channel_id: 7, last_seq: 42, epoch: 'e2',
    })
    ws.disconnect()
    expect(ws.lastSeq(7)).toBeUndefined()
  })
})
