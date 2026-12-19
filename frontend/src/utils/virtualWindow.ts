/**
 * Window math for the virtualized message list (#38).
 *
 * The feed renders only the items intersecting the viewport (plus an
 * overscan margin) and replaces the rest with two spacers whose heights
 * come from measured row heights where available and estimates otherwise.
 * Keeping the math pure makes the scroll behaviour unit-testable without
 * a real layout engine.
 */
export interface VirtualWindow {
  /** First rendered index (inclusive). */
  start: number
  /** Last rendered index (exclusive). */
  end: number
  /** Height of the spacer standing in for items before `start`. */
  topSpacer: number
  /** Height of the spacer standing in for items from `end` on. */
  bottomSpacer: number
  /** Sum of every item height (the spacer-inclusive list height). */
  totalHeight: number
}

export function prefixSums(heights: number[]): number[] {
  const prefix = new Array<number>(heights.length + 1)
  prefix[0] = 0
  for (let i = 0; i < heights.length; i += 1) {
    prefix[i + 1] = prefix[i] + Math.max(0, heights[i] || 0)
  }
  return prefix
}

/** Index of the item containing `offset` (clamped to the list bounds). */
export function indexAtOffset(prefix: number[], offset: number): number {
  const count = prefix.length - 1
  if (count <= 0) return 0
  if (offset <= 0) return 0
  if (offset >= prefix[count]) return count - 1
  let lo = 0
  let hi = count - 1
  while (lo < hi) {
    const mid = Math.floor((lo + hi) / 2)
    if (prefix[mid + 1] <= offset) lo = mid + 1
    else hi = mid
  }
  return lo
}

export function computeVirtualWindow(
  heights: number[],
  scrollTop: number,
  viewportHeight: number,
  overscanPx = 800,
): VirtualWindow {
  const prefix = prefixSums(heights)
  const totalHeight = prefix[heights.length]
  if (heights.length === 0) {
    return { start: 0, end: 0, topSpacer: 0, bottomSpacer: 0, totalHeight: 0 }
  }
  const clampedScrollTop = Math.min(Math.max(0, scrollTop), totalHeight)
  const top = Math.max(0, clampedScrollTop - overscanPx)
  const bottom = Math.min(
    totalHeight,
    Math.max(top, clampedScrollTop + Math.max(0, viewportHeight) + overscanPx),
  )
  const start = indexAtOffset(prefix, top)
  // `end` is the first item starting at or after `bottom`, so every item
  // intersecting [top, bottom) is rendered.
  let end = indexAtOffset(prefix, bottom)
  if (prefix[end] < bottom) end += 1
  end = Math.min(heights.length, Math.max(end, start + 1))
  return {
    start,
    end,
    topSpacer: prefix[start],
    bottomSpacer: totalHeight - prefix[end],
    totalHeight,
  }
}

/**
 * Rough row height before measurement. Long agent replies dominate the
 * list, so scale with content length; the measured cache replaces this
 * as soon as a row has actually rendered.
 */
export function estimateMessageHeight(content: string, senderType: string): number {
  if (senderType === 'system') return 44
  const lines = content.split('\n').reduce(
    (sum, line) => sum + Math.max(1, Math.ceil(line.length / 42)),
    0,
  )
  return Math.min(640, 56 + lines * 20)
}
