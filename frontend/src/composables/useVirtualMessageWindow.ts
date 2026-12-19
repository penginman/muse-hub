import { computed, ref, type Ref } from 'vue'
import { computeVirtualWindow, estimateMessageHeight } from '@/utils/virtualWindow'
import type { MessageOut } from '@/types/muse'

export interface VirtualMessageWindowOptions {
  messages: () => MessageOut[]
  isGrouped: (idx: number) => boolean
  showDateDivider: (idx: number) => boolean
  feedRef: Ref<HTMLElement | null>
  messageNodes: () => HTMLElement[]
  isStickToBottom: () => boolean
  /** Called after measureRows compensates scrollTop so the caller can
   *  keep its own scroll bookkeeping (lastScrollTop) in sync. */
  onScrollCompensated: (scrollTop: number) => void
}

/**
 * Message-list virtualization (#38, extracted from ChatMessageFeed for
 * the 400-line component gate in #40): above the threshold only the
 * viewport window (plus overscan) is in the DOM; spacers stand in for
 * the rest using measured row heights where available. Below the
 * threshold the list renders in full, exactly as before.
 */
export function useVirtualMessageWindow(options: VirtualMessageWindowOptions) {
  const VIRTUAL_THRESHOLD = 90
  const DATE_DIVIDER_HEIGHT = 44
  const scrollTopState = ref(0)
  const viewportHeightState = ref(0)
  const measuredHeights = new Map<number, number>()
  const measuredVersion = ref(0)
  const virtualEnabled = computed(() => options.messages().length > VIRTUAL_THRESHOLD)
  const itemHeights = computed(() => {
    void measuredVersion.value
    return options.messages().map((msg, idx) => {
      const measured = measuredHeights.get(msg.id)
      if (measured !== undefined) return measured
      const margin = idx === 0 ? 0 : options.isGrouped(idx) ? 4 : 16
      return estimateMessageHeight(msg.content, msg.sender_type)
        + margin + (options.showDateDivider(idx) ? DATE_DIVIDER_HEIGHT : 0)
    })
  })
  const windowRange = computed(() => {
    if (!virtualEnabled.value) {
      return { start: 0, end: options.messages().length, topSpacer: 0, bottomSpacer: 0, totalHeight: 0 }
    }
    return computeVirtualWindow(
      itemHeights.value, scrollTopState.value, viewportHeightState.value || 600, 800,
    )
  })
  const visibleMessages = computed(() =>
    options.messages()
      .slice(windowRange.value.start, windowRange.value.end)
      .map((msg, i) => ({ msg, idx: windowRange.value.start + i })),
  )

  let measuring = false
  function measureRows() {
    const feed = options.feedRef.value
    if (!virtualEnabled.value || measuring || !feed) return
    measuring = true
    try {
      const feedTop = feed.getBoundingClientRect().top
      const messages = options.messages()
      const indexById = new Map(messages.map((m, i) => [m.id, i]))
      let changed = false
      let deltaAboveViewport = 0
      for (const node of options.messageNodes()) {
        if (!node.offsetHeight) continue
        const id = Number(node.dataset.msgId)
        const idx = indexById.get(id)
        if (idx === undefined) continue
        const marginTop = Number.parseFloat(getComputedStyle(node).marginTop) || 0
        const height = node.offsetHeight + marginTop
          + (options.showDateDivider(idx) ? DATE_DIVIDER_HEIGHT : 0)
        const previous = itemHeights.value[idx]
        if (Math.abs(height - (measuredHeights.get(id) ?? previous)) < 1) continue
        measuredHeights.delete(id)
        measuredHeights.set(id, height)
        // Bound the cache on very long sessions (oldest measurements go
        // first; those rows fall back to estimates until re-rendered).
        while (measuredHeights.size > 3000) {
          const oldest = measuredHeights.keys().next().value
          if (oldest === undefined) break
          measuredHeights.delete(oldest)
        }
        changed = true
        // A row wholly above the viewport changing height shifts everything
        // below it; compensate scroll so the visible anchor does not jump.
        if (node.getBoundingClientRect().bottom <= feedTop + 1) {
          deltaAboveViewport += height - previous
        }
      }
      if (changed) {
        measuredVersion.value += 1
        if (deltaAboveViewport && !options.isStickToBottom()) {
          feed.scrollTop += deltaAboveViewport
          scrollTopState.value = feed.scrollTop
          options.onScrollCompensated(feed.scrollTop)
        }
      }
    } finally {
      measuring = false
    }
  }

  return {
    virtualEnabled,
    itemHeights,
    windowRange,
    visibleMessages,
    scrollTopState,
    viewportHeightState,
    measureRows,
  }
}
