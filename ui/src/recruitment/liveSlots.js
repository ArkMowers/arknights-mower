import { matchingPool, calculateRecruitCombinations, annotateCandidate } from './calculator'
import { comboKey, clockTime, rareTagStyle } from './format'
import { bestCombinationForTags } from './manual'
import { isRareTag, RARE_TAGS } from './tags'
import { slotTiming } from './slotTiming'

export function currentSlots(overview, manualItems) {
  return [1, 2, 3, 4].map((slot) => {
    const source = overview?.slots?.find((r) => r?.slot === slot) ?? { slot, state: 'unknown' }
    const pending =
      source.state !== 'locked'
        ? manualItems?.find(
            (r) => r?.slot === slot && ['awaiting_choice', 'queued'].includes(r.status)
          )
        : null
    const snapshot = pending?.tags?.length || pending?.status === 'queued' ? pending : source
    const tags = [
      ...new Set(
        (snapshot.tags ?? []).map((t) => (typeof t === 'string' ? t : t?.tag)).filter(Boolean)
      )
    ].slice(0, 5)
    const selected = Array.isArray(snapshot.selected_tags)
      ? snapshot.selected_tags.filter((t) => typeof t === 'string' && t).slice(0, 3)
      : null
    const status = pending?.status ?? (source.collected ? 'available' : source.state)
    const forecast =
      status === 'recruiting' && source.link_status === 'recovered_unverified' && !selected
        ? source.forecast
        : null
    // 相同公招位在换标签、开始招募或切换账号后不能沿用上一次的操作。
    const key = JSON.stringify([
      slot,
      status,
      source.version,
      pending?.id,
      snapshot.tag_group_id,
      source.started_at,
      snapshot.duration_minutes,
      tags,
      selected
    ])
    return {
      key,
      slot,
      status,
      source,
      snapshot,
      tags,
      selected,
      forecast,
      pending,
      minutes: snapshot.duration_minutes,
      // 直接招募和刷新都要核对一整组标签。手动选择使用已保存的组合。
      editable:
        status === 'awaiting_choice' ? tags.length > 0 : status === 'available' && tags.length === 5
    }
  })
}

export function liveState(row, preview, now, failure) {
  const timing = slotTiming(row.source, now)
  const queued = row.status === 'queued' || !!preview?.hire
  const executing = !!preview?.running || row.pending?.status_detail === 'starting'
  const expired = row.status === 'recruiting' && timing.remaining === 0 && !preview?.rush
  const running = row.status === 'recruiting' && timing.remaining > 0
  const unresolved = failure && !(row.source.observed_at > failure.updated_at)
  const unconfirmed =
    !!unresolved &&
    ['collect', 'check'].includes(failure.action) &&
    (row.status === 'completed' || (expired && timing.finish <= failure.updated_at))
  const issue =
    !preview &&
    unresolved &&
    (unconfirmed || now - failure.updated_at < 120) &&
    !(running && failure.action === 'collect')
      ? failure.error
      : ''
  const estimated = expired && !unconfirmed
  const canStart = row.editable && !queued && !preview?.refresh && !preview?.check
  const needsCheck =
    !preview &&
    !row.pending &&
    (unconfirmed ||
      row.status === 'unknown' ||
      (row.status === 'available' && row.tags.length !== 5) ||
      estimated ||
      (row.status === 'recruiting' && timing.progress === null))
  const selected = preview?.hire?.tags ?? row.selected
  const minutes = preview?.hire?.minutes ?? row.minutes
  return {
    ...row,
    timing,
    estimated,
    status: unconfirmed ? 'unknown' : estimated ? 'completed' : row.status,
    issue,
    queued,
    executing,
    canStart,
    rare:
      canStart || (needsCheck && row.status === 'available')
        ? RARE_TAGS.find((tag) => row.tags.includes(tag))
        : undefined,
    needsCheck,
    canCheck: !preview && !queued,
    canRush: (queued || running) && !preview?.rush && !executing && !preview?.check,
    preview,
    selected,
    minutes,
    forecastTags: selected ?? row.forecast?.selected_tags ?? null,
    forecastMinutes: minutes ?? row.forecast?.duration_minutes
  }
}

// 组件引用数组在重绘后不一定按号位排序。只跳过正在交互的公招位。
export function rotateNextSlot(slots, lastSlot) {
  const visible = new Set(slots.map((s) => s.displayed))
  for (let offset = 0; offset < 4; offset++) {
    const number = ((lastSlot + offset) % 4) + 1
    const slot = slots.find((s) => s.slot === number)
    if (slot && !slot.interacting && slot.rotate(visible)) return number
  }
  return lastSlot
}

export function slotTagColor(tag) {
  return tag === '支援机械' ? 'var(--rc-star-3)' : rareTagStyle(tag)?.color
}

export function nextNotice(rows) {
  for (const tag of RARE_TAGS) {
    const row = rows.find((row) => row.rare === tag)
    if (row) return { text: row.slot + ' 号位发现「' + tag + '」', tag }
  }
  const complete = rows.filter((r) => r.status === 'completed' && !r.preview?.collect)
  if (complete.length)
    return {
      text:
        complete.map((r) => r.slot).join('、') +
        (complete.some((r) => r.estimated) ? ' 号位预计已完成' : ' 号位招募完成')
    }
  const next = rows
    .filter((r) => r.status === 'recruiting' && r.timing.remaining > 0 && !r.preview?.rush)
    .sort((a, b) => a.timing.finish - b.timing.finish)[0]
  if (next) return { text: next.slot + ' 号位预计 ' + clockTime(next.timing.finish) + ' 完成' }
  const queued = rows.find((r) => r.queued || r.preview)
  if (queued) return { text: queued.slot + ' 号位等待 Mower 执行' }
  return null
}

// 已选标签没有记录时不能拿识别到的所有标签代替。空数组表示确实没选标签。
export function forecastOperators(selected, minutes, roster, events = []) {
  if (!Array.isArray(selected)) return []
  const duration =
    minutes ?? (selected.includes('支援机械') ? 230 : selected.includes('新手') ? 60 : 540)
  const min = duration <= 230 ? 1 : duration < 460 ? 2 : 3
  const counts = new Map()
  for (const e of events) {
    const id = e?.payload?.char_id
    if (id && e.kind === 'result_observed') counts.set(id, (counts.get(id) || 0) + 1)
  }
  return matchingPool(selected)
    .filter((op) => op.stars >= min)
    .map((op) => annotateCandidate(op, roster))
    .sort((a, b) => a.stars - b.stars || (counts.get(b.charId) || 0) - (counts.get(a.charId) || 0))
}

export function canSubmitManualChoice(combinations, tags, minutes) {
  // 自动公招保存的组合不含「新手」，一小时选法需要核对全部标签。
  if (minutes === 60)
    return tags.includes('新手') && matchingPool(tags).some((op) => op.stars === 2)
  return !!bestCombinationForTags(combinations, tags)
}

export function slotChoices(tags, roster, initial, initialMinutes) {
  const combinations = calculateRecruitCombinations(tags, roster)
  // 同一组标签也可能有不同招募时长，带回时沿用计算器显示的那份名单。
  if (initial?.length && initialMinutes) {
    const selected = comboKey(initial)
    const index = combinations.findIndex(
      (c) => c.durationMinutes === initialMinutes && comboKey(c.tags) === selected
    )
    if (index > 0) combinations.unshift(...combinations.splice(index, 1))
  }
  const rare = tags.filter(isRareTag)
  const groups = new Map()
  const byTags = new Map()
  const covers = new Set()
  for (const combination of combinations) {
    const key = comboKey(combination.tags)
    if (byTags.has(key)) continue
    byTags.set(key, combination)
    if (rare.length && !combination.tags.some(isRareTag)) continue
    const signature =
      combination.mode +
      ':' +
      combination.candidates
        .map((op) => op.charId)
        .sort()
        .join(',')
    const group = groups.get(signature)
    if (group) {
      if (combination.tags.length < group.tags.length) Object.assign(group, combination)
      group.keys.push(key)
      continue
    }
    groups.set(signature, { ...combination, keys: [key] })
  }
  const sorted = [...groups.values()].sort(
    (a, b) =>
      b.guaranteedStars - a.guaranteedStars ||
      a.candidates.length - b.candidates.length ||
      a.tags.length - b.tags.length
  )
  // 先给范围较小的组合分配头像。同组只展示保底星级，完整名单保留其他星级。
  for (const group of sorted) {
    const candidates = group.candidates.filter((op) => op.stars === group.guaranteedStars)
    group.faces = candidates
      .sort((a, b) => Number(covers.has(a.charId)) - Number(covers.has(b.charId)))
      .slice(0, 3)
    for (const face of group.faces) covers.add(face.charId)
  }
  const defaultIndex = rare.length
    ? sorted.findIndex((group) => group.keys.includes(comboKey([rare[0]])))
    : -1
  if (defaultIndex > 0) sorted.unshift(...sorted.splice(defaultIndex, 1))
  return { groups: sorted, byTags }
}

export function previewTransition(row, action, choice) {
  const current = row.preview || {}
  if (action === 'undo') {
    if (current.rush && current.hire) return { hire: current.hire }
    return null
  }
  if (action === 'check' && row.canCheck) return { check: true }
  if (current.check) return row.preview
  if (action === 'hire' && row.canStart && !row.pending && choice) return { hire: choice }
  if (action === 'refresh' && row.canStart) return { refresh: true }
  if (action === 'rush' && row.canRush) return { ...current, rush: true }
  if (action === 'collect' && row.status === 'completed') return { collect: true }
  return row.preview
}
