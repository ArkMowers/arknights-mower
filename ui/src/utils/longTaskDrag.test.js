import { describe, expect, it } from 'vitest'
import { dragEdge, dragWindow, pieceEdges, windowShape } from './longTaskDrag'

const hours = (value) => value * 60

describe('dragging long-task windows in the week chart', () => {
  it('tells which edges of a drawn block belong to the window', () => {
    expect(windowShape(hours(8), hours(12))).toBe('same-day')
    expect(windowShape(hours(4), 0)).toBe('to-midnight')
    expect(windowShape(hours(22), hours(2))).toBe('overnight')
    expect(windowShape(hours(8), hours(8))).toBe('all-day')
    expect(pieceEdges(hours(8), hours(12), { start: hours(8) })).toEqual({
      start: true,
      end: true,
      move: true
    })
    // 跨过零点：当天那块只有开始边，次日那块只有停止边，都不能整段移动。
    expect(pieceEdges(hours(22), hours(2), { start: hours(22) })).toEqual({
      start: true,
      end: false,
      move: false
    })
    expect(pieceEdges(hours(22), hours(2), { start: 0 })).toEqual({
      start: false,
      end: true,
      move: false
    })
    expect(pieceEdges(0, 0, { start: 0 })).toEqual({ start: true, end: true, move: false })
  })

  it('moves an edge in 15-minute steps and keeps at least 15 minutes', () => {
    expect(dragEdge(hours(8), hours(12), 'start', hours(9) + 7)).toEqual({
      start: hours(9),
      end: hours(12)
    })
    expect(dragEdge(hours(8), hours(12), 'start', hours(13))).toEqual({
      start: hours(12) - 15,
      end: hours(12)
    })
    expect(dragEdge(hours(8), hours(12), 'end', hours(18) + 8)).toEqual({
      start: hours(8),
      end: hours(18) + 15
    })
    // 停止边拖到 24:00 时保存为 0:00，表示运行到当天结束。
    expect(dragEdge(hours(8), hours(12), 'end', hours(24))).toEqual({ start: hours(8), end: 0 })
  })

  it('keeps windows that run to midnight, past midnight or all day in their shape', () => {
    // 4:00–24:00 的开始边拖回 0:00 就是全天。
    expect(dragEdge(hours(4), 0, 'start', 0)).toEqual({ start: 0, end: 0 })
    expect(dragEdge(hours(4), 0, 'end', hours(20))).toEqual({ start: hours(4), end: hours(20) })
    expect(dragEdge(hours(22), hours(2), 'start', hours(1))).toEqual({
      start: hours(2) + 15,
      end: hours(2)
    })
    expect(dragEdge(hours(22), hours(2), 'end', hours(5), { start: 0 })).toEqual({
      start: hours(22),
      end: hours(5)
    })
    expect(dragEdge(0, 0, 'start', hours(6))).toEqual({ start: hours(6), end: 0 })
    expect(dragEdge(0, 0, 'end', hours(6))).toEqual({ start: 0, end: hours(6) })
  })

  it('preserves minute-precision edges when there is no room for a full step', () => {
    expect(dragEdge(0, 10, 'start', 15)).toEqual({ start: 0, end: 10 })
    expect(dragEdge(5, 10, 'start', 0)).toEqual({ start: 0, end: 10 })
    expect(dragEdge(1435, 1439, 'end', 1425)).toEqual({ start: 1435, end: 1439 })
    expect(dragEdge(1435, 0, 'start', 1440)).toEqual({ start: 1435, end: 0 })
    expect(dragEdge(1435, 1430, 'start', 1425)).toEqual({ start: 1435, end: 1430 })
    expect(dragEdge(10, 5, 'end', 15, { start: 0 })).toEqual({ start: 10, end: 5 })
  })

  it('never snaps a saved edge opposite to the direction of the drag', () => {
    expect(dragEdge(480, 725, 'end', 726)).toEqual({ start: 480, end: 725 })
    expect(dragEdge(493, 720, 'start', 492)).toEqual({ start: 493, end: 720 })
    expect(dragEdge(488, 720, 'start', 488)).toEqual({ start: 488, end: 720 })
  })

  it('moves a whole window without changing its length or leaving the day', () => {
    expect(dragWindow(hours(8), hours(12), hours(2) + 5)).toEqual({
      start: hours(10),
      end: hours(14)
    })
    expect(dragWindow(hours(8), hours(12), hours(20))).toEqual({ start: hours(20), end: 0 })
    expect(dragWindow(hours(4), 0, -hours(6))).toEqual({ start: 0, end: hours(20) })
  })
})
