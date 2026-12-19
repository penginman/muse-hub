import { describe, expect, it } from 'vitest'
import { computeVirtualWindow, estimateMessageHeight, indexAtOffset, prefixSums } from '@/utils/virtualWindow'

describe('virtualWindow', () => {
  const heights = Array.from({ length: 200 }, () => 100)

  it('只渲染视口+overscan 窗口，spacer 补齐其余高度', () => {
    const win = computeVirtualWindow(heights, 5000, 600, 800)
    expect(win.start).toBe(42)
    expect(win.end).toBe(64)
    expect(win.topSpacer).toBe(4200)
    expect(win.bottomSpacer).toBe(20000 - 6400)
    expect(win.totalHeight).toBe(20000)
    expect(win.topSpacer + (win.end - win.start) * 100 + win.bottomSpacer).toBe(win.totalHeight)
  })

  it('顶部与底部（含超界 scrollTop）窗口钳制正确', () => {
    expect(computeVirtualWindow(heights, 0, 600, 800)).toMatchObject({ start: 0, topSpacer: 0 })
    const tail = computeVirtualWindow(heights, Number.MAX_SAFE_INTEGER, 600, 800)
    expect(tail.end).toBe(200)
    expect(tail.bottomSpacer).toBe(0)
    expect(tail.start).toBeLessThan(200)
    expect(tail.end - tail.start).toBeGreaterThan(1)
  })

  it('空列表与变高行', () => {
    expect(computeVirtualWindow([], 100, 600)).toEqual({
      start: 0, end: 0, topSpacer: 0, bottomSpacer: 0, totalHeight: 0,
    })
    const prefix = prefixSums([50, 200, 50])
    expect(indexAtOffset(prefix, 0)).toBe(0)
    expect(indexAtOffset(prefix, 49)).toBe(0)
    expect(indexAtOffset(prefix, 50)).toBe(1)
    expect(indexAtOffset(prefix, 299)).toBe(2)
    expect(indexAtOffset(prefix, 9999)).toBe(2)
  })

  it('估高随内容增长且有上限，系统消息为矮行', () => {
    expect(estimateMessageHeight('hi', 'system')).toBe(44)
    expect(estimateMessageHeight('x'.repeat(400), 'agent'))
      .toBeGreaterThan(estimateMessageHeight('hi', 'agent'))
    expect(estimateMessageHeight('x'.repeat(100000), 'agent')).toBe(640)
  })
})
