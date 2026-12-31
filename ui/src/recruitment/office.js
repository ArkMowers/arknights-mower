import { countdownText } from './format'

export function officeCurrent(latest, now = Date.now() / 1000, staffing) {
  const capacity = Number.isInteger(latest?.capacity) && latest.capacity > 0 ? latest.capacity : 3
  let available =
    Number.isInteger(latest?.available) && latest.available >= 0 && latest.available <= capacity
      ? latest.available
      : null
  const observedAt = Number.isFinite(latest?.observed_at) ? latest.observed_at : null
  const remaining = Number.isFinite(latest?.remaining_seconds) ? latest.remaining_seconds : null
  let nextAt = Number.isFinite(latest?.next_refresh_at)
    ? latest.next_refresh_at
    : observedAt !== null && remaining !== null
      ? observedAt + remaining
      : null
  const paused = staffing && staffing.source !== 'none' && !staffing.officeOccupied
  const cycle =
    latest?.estimated_cycle_seconds > 0 ? latest.estimated_cycle_seconds : staffing?.cycleSeconds
  const estimated =
    !paused && available !== null && available < capacity && nextAt !== null && nextAt <= now
  if (estimated) {
    const recovered = cycle > 0 ? 1 + Math.floor((now - nextAt) / cycle) : 1
    available = Math.min(capacity, available + recovered)
    nextAt = cycle > 0 && available < capacity ? nextAt + cycle * recovered : null
  }
  const full = available === capacity
  const nextText = full
    ? '使用后继续恢复'
    : nextAt === null
      ? '—'
      : nextAt <= now
        ? '预计已恢复'
        : countdownText(nextAt - now)
  const office =
    latest?.source === 'office' || Number.isFinite(latest?.progress_percent)
      ? latest
      : latest?.office_observation
  const progress =
    Number.isFinite(office?.progress_percent) &&
    office.progress_percent >= 0 &&
    office.progress_percent <= 100
      ? office.progress_percent
      : null
  return {
    available,
    estimated,
    capacity,
    full,
    observedAt,
    nextAt,
    nextText,
    progress:
      !paused && nextAt !== null && cycle > 0 && nextAt > now && nextAt - now <= cycle
        ? Math.floor(100 * (1 - (nextAt - now) / cycle))
        : estimated
          ? null
          : progress,
    progressObservedAt: progress === null ? null : office.observed_at
  }
}
