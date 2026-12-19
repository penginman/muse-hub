import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import { ApiError } from '@/api/client'

/**
 * Offline outbox (#38): messages composed while the network is down (or
 * whose send failed with a network/5xx error) are persisted here and
 * flushed FIFO when connectivity returns, instead of bouncing back into
 * the composer as a failure toast.
 *
 * Duplicate safety without a server idempotency key: an entry's attempt
 * counter is persisted *before* each send. If the process dies or the
 * response is lost after the server accepted the message, the next flush
 * reconciles first (the caller checks whether an equivalent human
 * message already landed after the entry's baseline) and only resends
 * when reconciliation finds nothing.
 */
export interface OutboxEntry {
  id: string
  channelId: number
  content: string
  mode: 'chat' | 'discuss'
  attachmentIds: string[]
  createdAt: number
  attempts: number
  /** Highest message id known in the channel when queued (0 = unknown). */
  baselineMessageId: number
  /** Username that queued it; never auto-send under another account. */
  owner?: string
}

export interface OutboxFlushResult {
  sent: number
  /** Entries dropped because the server definitively rejected them (4xx). */
  dropped: Array<{ entry: OutboxEntry; error: unknown }>
  remaining: number
}

export const OUTBOX_KEY = 'muse-hub:outbox:v1'
const MAX_ENTRIES = 50
const MAX_AGE_MS = 7 * 24 * 60 * 60 * 1000

function safeStorage(): Storage | null {
  try {
    return typeof localStorage === 'undefined' ? null : localStorage
  } catch {
    return null
  }
}

function loadEntries(): OutboxEntry[] {
  const storage = safeStorage()
  if (!storage) return []
  try {
    const raw = storage.getItem(OUTBOX_KEY)
    if (!raw) return []
    const parsed = JSON.parse(raw) as unknown
    if (!Array.isArray(parsed)) return []
    const cutoff = Date.now() - MAX_AGE_MS
    return parsed
      .filter((item): item is OutboxEntry => {
        if (!item || typeof item !== 'object') return false
        const e = item as Record<string, unknown>
        return (
          typeof e.id === 'string' && e.id.length > 0
          && Number.isInteger(e.channelId) && (e.channelId as number) > 0
          && typeof e.content === 'string'
          && (e.mode === 'chat' || e.mode === 'discuss')
          && Array.isArray(e.attachmentIds)
          && typeof e.createdAt === 'number' && e.createdAt >= cutoff
        )
      })
      .map((e) => ({
        ...e,
        attachmentIds: e.attachmentIds.filter((id): id is string => typeof id === 'string'),
        attempts: Number.isInteger(e.attempts) ? e.attempts : 0,
        baselineMessageId: Number.isInteger(e.baselineMessageId) ? e.baselineMessageId : 0,
      }))
      .slice(-MAX_ENTRIES)
  } catch {
    return []
  }
}

function newEntryId(): string {
  try {
    return crypto.randomUUID()
  } catch {
    return `outbox-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`
  }
}

/** 4xx (except auth/timeout/rate-limit) will never succeed on retry. */
export function isDefinitiveRejection(err: unknown): boolean {
  return err instanceof ApiError
    && err.status >= 400 && err.status < 500
    && ![401, 408, 429].includes(err.status)
}

export const useOutboxStore = defineStore('outbox', () => {
  const entries = ref<OutboxEntry[]>(loadEntries())
  const pendingCount = computed(() => entries.value.length)
  let flushing: Promise<OutboxFlushResult> | null = null

  function persist() {
    const storage = safeStorage()
    if (!storage) return
    try {
      if (entries.value.length === 0) storage.removeItem(OUTBOX_KEY)
      else storage.setItem(OUTBOX_KEY, JSON.stringify(entries.value))
    } catch {
      // Storage full/unavailable: the queue still works for this session.
    }
  }

  function pendingForChannel(channelId: number, owner?: string): number {
    return entries.value.filter(
      (e) => e.channelId === channelId && (!owner || !e.owner || e.owner === owner),
    ).length
  }

  function enqueue(input: {
    channelId: number
    content: string
    mode: 'chat' | 'discuss'
    attachmentIds: string[]
    baselineMessageId?: number
    /** True when a send was already attempted and may have landed. */
    attempted?: boolean
    owner?: string
  }): OutboxEntry {
    const entry: OutboxEntry = {
      id: newEntryId(),
      channelId: input.channelId,
      content: input.content,
      mode: input.mode,
      attachmentIds: [...input.attachmentIds],
      createdAt: Date.now(),
      attempts: input.attempted ? 1 : 0,
      baselineMessageId: input.baselineMessageId ?? 0,
      ...(input.owner ? { owner: input.owner } : {}),
    }
    entries.value = [...entries.value, entry].slice(-MAX_ENTRIES)
    persist()
    return entry
  }

  function remove(id: string) {
    entries.value = entries.value.filter((e) => e.id !== id)
    persist()
  }

  /**
   * Send queued entries in order. Stops at the first transient failure
   * (network/5xx) so ordering is preserved; definitively rejected
   * entries are dropped and reported so the caller can surface them.
   * Concurrent calls share one flush.
   */
  function flush(
    send: (entry: OutboxEntry) => Promise<void>,
    reconcile?: (entry: OutboxEntry) => Promise<boolean>,
    eligible?: (entry: OutboxEntry) => boolean,
  ): Promise<OutboxFlushResult> {
    if (flushing) return flushing
    flushing = (async (): Promise<OutboxFlushResult> => {
      const result: OutboxFlushResult = { sent: 0, dropped: [], remaining: 0 }
      // Snapshot ids: entries queued mid-flush wait for the next flush,
      // which the caller triggers again if anything remains.
      for (const id of entries.value.map((e) => e.id)) {
        const entry = entries.value.find((e) => e.id === id)
        if (!entry || (eligible && !eligible(entry))) continue
        try {
          if (entry.attempts > 0 && reconcile && await reconcile(entry)) {
            remove(entry.id)
            result.sent += 1
            continue
          }
          entry.attempts += 1
          persist()
          await send(entry)
          remove(entry.id)
          result.sent += 1
        } catch (err) {
          if (isDefinitiveRejection(err)) {
            remove(entry.id)
            result.dropped.push({ entry, error: err })
            continue
          }
          break
        }
      }
      result.remaining = entries.value.length
      return result
    })().finally(() => {
      flushing = null
    })
    return flushing
  }

  return { entries, pendingCount, pendingForChannel, enqueue, remove, flush }
})
