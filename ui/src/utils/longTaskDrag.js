// 拖动本周安排中的色块修改空闲长任务的时段：按住两端改开始或停止时间，按住中间整段移动，
// 以 15 分钟为单位。时间用一天中的分钟数表示；停止时间 1440 保存为 0:00，表示运行到当天结束。
export const DAY = 1440
export const STEP = 15

const snap = (minutes) => Math.round(minutes / STEP) * STEP
const clamp = (value, min, max) => Math.min(Math.max(value, min), max)

// 时段的形状：全天（起止相同）、当天内、运行到当天结束（停止为 0:00），或跨过零点到次日。
export function windowShape(start, end) {
  if (start === end) return 'all-day'
  if (start < end) return 'same-day'
  return end === 0 ? 'to-midnight' : 'overnight'
}

// 某一天画出的一块是时段的哪一部分，决定哪条边可以拖动、能否整段移动。
// 跨过零点的时段在当天只画到 24:00，次日从 0:00 画起：当天那块只有开始边，次日那块只有停止边。
export function pieceEdges(start, end, piece) {
  const shape = windowShape(start, end)
  if (shape === 'all-day') return { start: true, end: true, move: false }
  if (shape !== 'overnight') return { start: true, end: true, move: true }
  return piece?.start === 0
    ? { start: false, end: true, move: false }
    : { start: true, end: false, move: false }
}

// 拖动使用 15 分钟的刻度。已保存的边界在取整后会逆向移动时保留原值，
// 原本不足一格的时段也不能继续缩短。
export function dragEdge(start, end, edge, minute, piece = null) {
  const shape = windowShape(start, end)
  const origin = edge === 'start' ? (shape === 'all-day' ? 0 : start) : end
  const boundary = edge === 'end' && (end === 0 || shape === 'all-day') ? DAY : origin
  if (minute === boundary) return { start, end }
  const snapped = snap(minute)
  const target = minute > boundary ? Math.max(boundary, snapped) : Math.min(boundary, snapped)
  if (edge === 'start') {
    if (shape === 'same-day') return { start: clamp(target, 0, Math.max(start, end - STEP)), end }
    if (shape === 'overnight') {
      return { start: clamp(target, Math.min(start, end + STEP), Math.max(start, DAY - STEP)), end }
    }
    // 全天或运行到当天结束：开始时间之后一直运行到 24:00；拖回 0:00 时又是全天。
    const latest = shape === 'all-day' ? DAY - STEP : Math.max(start, DAY - STEP)
    return { start: clamp(target, 0, latest), end: 0 }
  }
  if (shape === 'all-day') return { start: 0, end: clamp(target, STEP, DAY) % DAY }
  if (shape === 'overnight' && piece?.start === 0) {
    return { start, end: clamp(target, Math.min(end, STEP), Math.max(end, start - STEP)) }
  }
  const stop = end === 0 ? DAY : end
  return { start, end: clamp(target, Math.min(stop, start + STEP), DAY) % DAY }
}

// 按住中间把整段移动 delta 分钟：时长不变，不移出当天。
export function dragWindow(start, end, delta) {
  const stop = end === 0 && start > 0 ? DAY : end
  const length = stop - start
  const next = clamp(start + snap(delta), 0, DAY - length)
  return { start: next, end: (next + length) % DAY }
}
