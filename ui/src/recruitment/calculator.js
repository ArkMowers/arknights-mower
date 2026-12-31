// 根据本地招募名单计算标签组合。森空岛数据只用于标注持有状态和潜能。
import recruitCatalog from '../../../arknights_mower/data/recruit.json'
import { avatarUrl } from './format'
import { TAG_CATEGORIES, tagCategory, isRareTag } from './tags'

const RAW_ENTRIES = Object.entries(recruitCatalog || {}).map(([charId, info]) => ({
  charId,
  name: typeof info?.name === 'string' ? info.name : charId,
  stars: Number.isInteger(info?.stars) ? info.stars : 3,
  tags: Array.isArray(info?.tags) ? info.tags.filter((t) => typeof t === 'string' && t) : []
}))

export const RECRUIT_POOL = Object.freeze(
  [...RAW_ENTRIES].sort(
    (left, right) => right.stars - left.stars || left.charId.localeCompare(right.charId)
  )
)

export const RECRUIT_BY_ID = new Map(RECRUIT_POOL.map((op) => [op.charId, op]))
export const RECRUIT_BY_NAME = new Map(RECRUIT_POOL.map((op) => [op.name, op]))

export const POOL_TAG_GROUPS = (() => {
  const tagSet = new Set()
  for (const op of RECRUIT_POOL) {
    for (const tag of op.tags) tagSet.add(tag)
  }
  const byCategory = new Map(TAG_CATEGORIES.map((cat) => [cat.key, []]))
  for (const tag of tagSet) {
    const key = tagCategory(tag)
    if (!byCategory.has(key)) byCategory.set(key, [])
    byCategory.get(key).push(tag)
  }
  return Object.freeze(
    TAG_CATEGORIES.map((cat) => ({
      ...cat,
      tags: Object.freeze(
        (byCategory.get(cat.key) || []).sort((a, b) => {
          const rareDiff = (isRareTag(b) ? 1 : 0) - (isRareTag(a) ? 1 : 0)
          return rareDiff || a.localeCompare(b, 'zh-CN')
        })
      )
    })).filter((cat) => cat.tags.length > 0)
  )
})()

export function combinationsOf(items, maxLen = 3) {
  const result = []
  const limit = Math.min(maxLen, items.length)
  function walk(start, acc) {
    if (acc.length >= 1) result.push([...acc])
    if (acc.length === limit) return
    for (let index = start; index < items.length; index += 1) {
      acc.push(items[index])
      walk(index + 1, acc)
      acc.pop()
    }
  }
  walk(0, [])
  return result
}

export function annotateCandidate(op, poolRoster = {}, guaranteedStars = null) {
  const rosterEntry = poolRoster && typeof poolRoster === 'object' ? poolRoster[op.charId] : null
  const owned = typeof rosterEntry?.owned === 'boolean' ? rosterEntry.owned : null
  const potential =
    Number.isInteger(rosterEntry?.potential) &&
    rosterEntry.potential >= 1 &&
    rosterEntry.potential <= 6
      ? rosterEntry.potential
      : null
  return {
    charId: op.charId,
    name: op.name,
    stars: op.stars,
    tags: op.tags,
    avatar: avatarUrl(op.name),
    owned,
    potential,
    unowned: owned === false,
    fullPotential: potential === 6,
    upside: Number.isInteger(guaranteedStars) ? op.stars > guaranteedStars : false
  }
}

export function matchingPool(tags) {
  const hasTop = tags.includes('高级资深干员')
  return RECRUIT_POOL.filter((op) => {
    if (!hasTop && op.stars === 6) return false
    return tags.every((tag) => op.tags.includes(tag))
  })
}

function tierPriority(stars) {
  if (stars === 6) return 60
  if (stars === 5) return 50
  if (stars === 4) return 40
  if (stars === 1) return 35
  if (stars === 3) return 20
  return 10
}

// 公招位最多提供五个标签。按干员反查时需要遍历该干员的全部标签。
export function calculateRecruitCombinations(selectedTags, poolRoster = {}) {
  const uniqueTags = [
    ...new Set(
      (Array.isArray(selectedTags) ? selectedTags : []).filter(
        (tag) => typeof tag === 'string' && tag.trim()
      )
    )
  ].slice(0, 6)

  if (!uniqueTags.length) return []

  const subsets = combinationsOf(uniqueTags, 3)
  const rows = []

  for (const tags of subsets) {
    const matched = matchingPool(tags)
    if (!matched.length) continue

    const hasTop = tags.includes('高级资深干员')
    const hasSenior = tags.includes('资深干员')
    const hasRobotTag = tags.includes('支援机械')
    const hasStarterTag = tags.includes('新手')

    // 招募 9 小时会排除一星和二星干员。
    if (!hasRobotTag && !hasStarterTag) {
      const eligible9h = hasTop
        ? matched.filter((op) => op.stars === 6)
        : matched.filter((op) => op.stars >= 3 && op.stars <= 5)

      if (eligible9h.length > 0) {
        const guaranteedStars = Math.min(...eligible9h.map((op) => op.stars))
        const maxStars = Math.max(...eligible9h.map((op) => op.stars))
        const sortedOps = [...eligible9h].sort(
          (a, b) =>
            (a.stars === guaranteedStars ? 0 : 1) - (b.stars === guaranteedStars ? 0 : 1) ||
            b.stars - a.stars ||
            a.charId.localeCompare(b.charId)
        )
        const candidates = sortedOps.map((op) => annotateCandidate(op, poolRoster, guaranteedStars))
        const minCandidates = candidates.filter((c) => c.stars === guaranteedStars)
        const sureLock = hasTop || hasSenior

        rows.push({
          key: `9h:${[...tags].sort().join('+')}`,
          mode: '9h',
          tags,
          durationMinutes: 540,
          durationLabel: '09:00',
          guaranteedStars,
          maxStars,
          sureLock,
          guaranteeLabel: sureLock
            ? `${guaranteedStars}★ 必得`
            : guaranteedStars >= 4
              ? `${guaranteedStars}★ 保底`
              : '3★ 及以上',
          advice: sureLock
            ? `招募 9 小时会保留「${hasTop ? '高级资深干员' : '资深干员'}」标签`
            : candidates.length === 1
              ? `标签全部保留时，只有${candidates[0].name}符合条件`
              : `标签全部保留时，有 ${candidates.length} 位干员符合条件`,
          candidates,
          minCandidateCount: minCandidates.length,
          unownedCount: candidates.filter((c) => c.unowned).length,
          minUnownedCount: minCandidates.filter((c) => c.unowned).length,
          priority: tierPriority(guaranteedStars)
        })
      }
    }

    // 没有支援机械标签时，也列出不包含二星和三星候选的支援机械组合。
    if (!hasTop && !hasSenior && !hasStarterTag) {
      const eligible350 = matched.filter((op) => op.stars >= 1 && op.stars <= 5)
      const robots = eligible350.filter((op) => op.stars === 1)
      const hasLowStarDilution = eligible350.some((op) => op.stars === 2 || op.stars === 3)

      if (robots.length > 0 && (hasRobotTag || !hasLowStarDilution)) {
        const sortedOps = [...eligible350].sort(
          (a, b) =>
            (a.stars === 1 ? 0 : 1) - (b.stars === 1 ? 0 : 1) ||
            b.stars - a.stars ||
            a.charId.localeCompare(b.charId)
        )
        const candidates = sortedOps.map((op) => annotateCandidate(op, poolRoster, 1))
        rows.push({
          key: `3h50:${[...tags].sort().join('+')}`,
          mode: '3h50',
          tags,
          durationMinutes: 230,
          durationLabel: '03:50',
          guaranteedStars: 1,
          maxStars: Math.max(...eligible350.map((op) => op.stars)),
          sureLock: false,
          guaranteeLabel: eligible350.length === robots.length ? '1★ 支援机械' : '含支援机械',
          advice:
            eligible350.length === 1
              ? `标签全部保留时，只有${robots[0].name}符合条件`
              : `招募 3 小时 50 分时，可能获得的干员中有 ${robots.length} 位支援机械`,
          candidates,
          minCandidateCount: robots.length,
          unownedCount: candidates.filter((c) => c.unowned).length,
          minUnownedCount: candidates.filter((c) => c.stars === 1 && c.unowned).length,
          priority: tierPriority(1) + (eligible350.length === robots.length ? 2 : 0)
        })
      }
    }

    if (hasStarterTag && !hasTop && !hasSenior && !hasRobotTag) {
      const starters = matched.filter((op) => op.stars === 2)
      if (starters.length > 0) {
        const candidates = starters.map((op) => annotateCandidate(op, poolRoster, 2))
        rows.push({
          key: `2star:${[...tags].sort().join('+')}`,
          mode: '1h',
          tags,
          durationMinutes: 60,
          durationLabel: '01:00',
          guaranteedStars: 2,
          maxStars: 2,
          sureLock: false,
          guaranteeLabel: '2★ 新手',
          advice: '招募 1 小时，保留「新手」标签时可获得二星干员',
          candidates,
          minCandidateCount: candidates.length,
          unownedCount: candidates.filter((c) => c.unowned).length,
          minUnownedCount: candidates.filter((c) => c.unowned).length,
          priority: tierPriority(2)
        })
      }
    }
  }

  return rows.sort(
    (left, right) =>
      right.priority - left.priority ||
      left.minCandidateCount - right.minCandidateCount ||
      left.tags.length - right.tags.length ||
      left.key.localeCompare(right.key, 'zh-CN')
  )
}

// 公招位优先展示已选标签。尚未选择时按全部可用标签计算推荐组合。
export function analyzeSlotPool(slotRow, poolRoster = {}) {
  const rawTags = Array.isArray(slotRow?.tags)
    ? slotRow.tags
        .map((item) => (typeof item === 'string' ? item : item?.tag))
        .filter((tag) => typeof tag === 'string' && tag)
    : []
  const selected = Array.isArray(slotRow?.selected_tags)
    ? slotRow.selected_tags.filter((tag) => typeof tag === 'string' && tag)
    : null
  const duration = Number.isInteger(slotRow?.duration_minutes) ? slotRow.duration_minutes : null

  if (selected && selected.length > 0) {
    const combos = calculateRecruitCombinations(selected, poolRoster)
    const preferredMode = duration !== null && duration <= 230 ? '3h50' : '9h'
    const exactKey = [...selected].sort().join('+')
    const exact =
      combos.find((c) => c.mode === preferredMode && [...c.tags].sort().join('+') === exactKey) ||
      combos.find((c) => [...c.tags].sort().join('+') === exactKey) ||
      combos.find((c) => c.mode === preferredMode) ||
      combos[0]
    if (exact) {
      const focusCandidates = exact.candidates.filter((c) => c.stars === exact.guaranteedStars)
      return {
        kind: 'selected',
        guaranteedStars: exact.guaranteedStars,
        badge: exact.guaranteeLabel,
        note: exact.advice,
        comboTags: exact.tags,
        candidates: (focusCandidates.length ? focusCandidates : exact.candidates).slice(0, 6),
        extraCount: Math.max(
          0,
          (focusCandidates.length ? focusCandidates.length : exact.candidates.length) - 6
        ),
        hasUnowned: exact.minUnownedCount > 0
      }
    }
  }

  // 空数组表示未选标签，和没有记录选项的情况分开处理。
  if (Array.isArray(slotRow?.selected_tags) && slotRow.selected_tags.length === 0) {
    return {
      kind: 'unselected',
      guaranteedStars: duration >= 460 ? 3 : null,
      badge: '未选标签',
      note: duration >= 460 ? '未选标签，保底三星' : '未选标签',
      comboTags: [],
      candidates: [],
      extraCount: 0,
      hasUnowned: false
    }
  }

  if (rawTags.length > 0) {
    const combos = calculateRecruitCombinations(rawTags, poolRoster)
    const best = combos[0]
    if (best) {
      const focusCandidates = best.candidates.filter((c) => c.stars === best.guaranteedStars)
      return {
        kind: 'available_preview',
        guaranteedStars: best.guaranteedStars,
        badge: best.guaranteeLabel,
        note: `推荐组合 ${best.tags.join(' + ')} · ${best.durationLabel}`,
        comboTags: best.tags,
        candidates:
          best.guaranteedStars >= 4 || best.guaranteedStars === 1
            ? focusCandidates.slice(0, 5)
            : [],
        extraCount:
          best.guaranteedStars >= 4 || best.guaranteedStars === 1
            ? Math.max(0, focusCandidates.length - 5)
            : 0,
        hasUnowned: best.minUnownedCount > 0
      }
    }
  }

  return null
}
