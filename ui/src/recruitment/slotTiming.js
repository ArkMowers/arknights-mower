import { countdownText } from './format'
import { formatTime } from './overview'

export function slotTiming(row, now) {
  const expected = Number.isFinite(row?.expected_finish_at) ? row.expected_finish_at : null
  const observedFinish = Number.isFinite(row?.observed_finish_at) ? row.observed_finish_at : null
  const finish = observedFinish ?? expected
  const started = Number.isFinite(row?.started_at) ? row.started_at : null
  const observed = Number.isFinite(row?.observed_at)
    ? '上次记录于 ' + formatTime(row.observed_at)
    : ''
  const estimated = expected === null ? '' : `预计完成时间为 ${formatTime(expected)}`
  if (row?.state === 'recruiting' && finish !== null && Number.isFinite(now)) {
    let note = estimated
    if (observedFinish !== null) {
      note = Number.isFinite(row.countdown_observed_at)
        ? `倒计时记录于 ${formatTime(row.countdown_observed_at)}`
        : '完成时间根据游戏内倒计时推算'
    }
    if (finish <= now) {
      const text =
        observedFinish === null ? '已到预计完成时间，等待下次检查' : '倒计时已结束，等待下次检查'
      return { text, note, progress: 100, finish, remaining: 0 }
    }
    // 跨次识别的匹配时长只用于估算进度，不补写开始时间，也不改变倒计时。
    const minutes =
      row.duration_minutes ??
      (observedFinish !== null && row.link_status === 'recovered_unverified'
        ? row.forecast?.duration_minutes
        : null)
    const duration =
      started !== null && finish > started
        ? finish - started
        : Number.isInteger(minutes) && minutes >= 60 && minutes <= 540
          ? minutes * 60
          : 0
    const remaining = finish - now
    const progress =
      duration >= remaining ? Math.min(99, Math.round(100 * (1 - remaining / duration))) : null
    return {
      text: '剩余 ' + countdownText(finish - now),
      note,
      progress,
      finish,
      remaining
    }
  }
  const descriptions = {
    recruiting: '暂无预计完成时间',
    completed: estimated || '待收取',
    available: '可以开始招募',
    locked: '升级人力办公室后解锁'
  }
  return {
    text: descriptions[row?.state] || '尚未记录这个公招位的状态',
    note: observed,
    progress: null,
    finish: null,
    remaining: null
  }
}
