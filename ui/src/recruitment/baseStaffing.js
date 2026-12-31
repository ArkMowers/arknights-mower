/**
 * 基建公招进驻、跨设施联动与休整轮换计算：
 * 复用 RIIC 演算引擎（incomeRecruitment / globalContext / morale / operatorInventory）
 * 与内置基建技能目录（building_skill.json + supplement.json），并关联排班表办公室轮换与森空岛持有状态。
 */
import buildingSkillCatalog from '../../../arknights_mower/data/building_skill.json'
import skillSupplement from '../../../arknights_mower/data/riic/supplement.json'
import { recruitmentEfficiency } from '@/riic/incomeRecruitment'
import { createDefaultConfig, createRoom } from '@/riic/vendor/domain/defaults'
import {
  hasOperatorSkill,
  inventoryOperatorRecords,
  operatorFor
} from '@/riic/vendor/domain/operatorContext'
import { compileOperatorInventory } from '@/riic/vendor/domain/operatorInventory'
import { OPERATORS } from '@/riic/vendor/domain/operators'
import { matchesRiicIdentity } from '@/riic/vendor/domain/riicIdentity'
import { buildRiicGlobalContext } from '@/riic/vendor/engine/globalContext'
import { currentMoraleRates } from '@/riic/vendor/engine/morale'
import { avatarUrl } from './format'

const OPERATORS_BY_NAME = new Map(OPERATORS.map((op) => [op.name, op]))

const SKILL_ICON_INDEX = (() => {
  const map = new Map()
  for (const source of [buildingSkillCatalog, skillSupplement]) {
    for (const op of source || []) {
      if (!op?.name || !Array.isArray(op.child_skill)) continue
      const list = map.get(op.name) || []
      for (const skill of op.child_skill) {
        list.push(skill)
      }
      map.set(op.name, list)
    }
  }
  return map
})()

const EXTENDABLE_SMILE_SKILLS = new Set([
  '左膀右臂',
  'S.W.E.E.P.',
  '零食网络',
  '清理协议',
  '替身',
  '必要责任',
  '护卫',
  '小小的领袖',
  '独善其身',
  '笑靥如春',
  '金盏花诗会',
  '捍卫之道',
  '博识生手',
  '点滴关照',
  '总工程师'
])

export const SOURCE_LABELS = {
  live: { label: '实时在岗', tone: 'live', note: '显示 Mower 运行时记录的进驻干员和心情' },
  saved: { label: '上次记录', tone: 'info', note: '显示上次保存的进驻干员和心情' },
  office_observation: {
    label: '办公室巡检记录',
    tone: 'info',
    note: '显示上次检查人力办公室时在岗的干员'
  },
  plan: {
    label: '按排班表显示',
    tone: 'muted',
    note: '暂无进驻记录，按主排班表显示计划进驻的干员'
  },
  none: { label: '暂无进驻记录', tone: 'muted', note: '运行基建排班或设置办公室排班后可查看' }
}

export function emptyBaseStaffing() {
  return {
    generated_at: null,
    source: 'none',
    observed_at: null,
    progression_available: false,
    office_level: 3,
    dorm_levels: [5, 5, 5, 5],
    office_plan: { primaries: [], replacements: [] },
    idle_office_operators: [],
    rooms: [],
    expedited_permit: {
      name: '加急许可',
      item_id: '7002',
      count: null,
      observed_at: null,
      source: null
    },
    pool_roster: {}
  }
}

function normalizeNameList(list) {
  if (!Array.isArray(list)) return []
  return list
    .filter((item) => typeof item === 'string' && item.trim())
    .map((item) => item.trim())
    .slice(0, 12)
}

function normalizePoolRoster(raw) {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return {}
  const out = {}
  for (const [charId, entry] of Object.entries(raw)) {
    if (!charId || !entry || typeof entry !== 'object') continue
    const owned = typeof entry.owned === 'boolean' ? entry.owned : null
    const potential =
      Number.isInteger(entry.potential) && entry.potential >= 1 && entry.potential <= 6
        ? entry.potential
        : null
    out[charId] = { owned, potential }
  }
  return out
}

export function normalizeBaseStaffing(raw) {
  const fallback = emptyBaseStaffing()
  if (!raw || typeof raw !== 'object') return fallback
  const source = Object.hasOwn(SOURCE_LABELS, raw.source) ? raw.source : 'none'
  const officeLevel =
    Number.isInteger(raw.office_level) && raw.office_level >= 1 && raw.office_level <= 3
      ? raw.office_level
      : 3
  const dormLevels =
    Array.isArray(raw.dorm_levels) && raw.dorm_levels.length === 4
      ? raw.dorm_levels.map((lv) => (Number.isInteger(lv) && lv >= 1 && lv <= 5 ? lv : 5))
      : [5, 5, 5, 5]
  const officePlan =
    raw.office_plan && typeof raw.office_plan === 'object'
      ? {
          primaries: normalizeNameList(raw.office_plan.primaries),
          replacements: normalizeNameList(raw.office_plan.replacements)
        }
      : { primaries: [], replacements: [] }
  const rooms = Array.isArray(raw.rooms)
    ? raw.rooms
        .filter((room) => room && typeof room.room === 'string' && Array.isArray(room.operators))
        .map((room) => ({
          room: room.room,
          room_type: typeof room.room_type === 'string' ? room.room_type : 'manufacture',
          label: typeof room.label === 'string' ? room.label : room.room,
          level: Number.isInteger(room.level) ? room.level : 3,
          operators: room.operators
            .filter((op) => op && typeof op.name === 'string' && op.name)
            .slice(0, 5)
            .map((op) => ({
              name: op.name,
              mood:
                typeof op.mood === 'number' &&
                Number.isFinite(op.mood) &&
                op.mood >= 0 &&
                op.mood <= 24
                  ? op.mood
                  : null,
              recorded_mood:
                typeof op.recorded_mood === 'number' && Number.isFinite(op.recorded_mood)
                  ? op.recorded_mood
                  : null,
              mood_observed_at:
                typeof op.mood_observed_at === 'number' && Number.isFinite(op.mood_observed_at)
                  ? op.mood_observed_at
                  : null,
              mood_source: typeof op.mood_source === 'string' ? op.mood_source : null,
              depletion_rate:
                typeof op.depletion_rate === 'number' &&
                Number.isFinite(op.depletion_rate) &&
                op.depletion_rate > 0
                  ? op.depletion_rate
                  : null,
              upper_limit:
                typeof op.upper_limit === 'number' && Number.isFinite(op.upper_limit)
                  ? op.upper_limit
                  : 24,
              lower_limit:
                typeof op.lower_limit === 'number' && Number.isFinite(op.lower_limit)
                  ? op.lower_limit
                  : 0,
              workaholic: Boolean(op.workaholic),
              owned: typeof op.owned === 'boolean' ? op.owned : null,
              phase: [0, 1, 2].includes(op.phase) ? op.phase : null,
              level: Number.isInteger(op.level) && op.level > 0 ? op.level : null
            }))
        }))
    : []
  const occupied = new Set(rooms.flatMap((room) => room.operators.map((op) => op.name)))
  const idle = new Map()
  if (['live', 'saved'].includes(source) && Array.isArray(raw.idle_office_operators)) {
    const planned = new Set([...officePlan.primaries, ...officePlan.replacements])
    for (const op of raw.idle_office_operators) {
      if (!planned.has(op?.name) || occupied.has(op.name)) continue
      const mood = Number.isFinite(op.mood) && op.mood >= 0 && op.mood <= 24 ? op.mood : null
      idle.set(op.name, { name: op.name, mood })
    }
  }
  const expedited = raw.expedited_permit
  return {
    generated_at:
      typeof raw.generated_at === 'number' && Number.isFinite(raw.generated_at)
        ? raw.generated_at
        : null,
    source,
    observed_at:
      typeof raw.observed_at === 'number' && Number.isFinite(raw.observed_at)
        ? raw.observed_at
        : null,
    progression_available: Boolean(raw.progression_available),
    office_level: officeLevel,
    dorm_levels: dormLevels,
    office_plan: officePlan,
    idle_office_operators: [...idle.values()],
    rooms,
    expedited_permit:
      expedited && typeof expedited === 'object'
        ? {
            name: '加急许可',
            item_id: '7002',
            count:
              Number.isInteger(expedited.count) && expedited.count >= 0 ? expedited.count : null,
            observed_at:
              typeof expedited.observed_at === 'number' && Number.isFinite(expedited.observed_at)
                ? expedited.observed_at
                : null,
            source: typeof expedited.source === 'string' ? expedited.source : null
          }
        : fallback.expedited_permit,
    pool_roster: normalizePoolRoster(raw.pool_roster)
  }
}

export function skillIconUrl(operatorName, skillName) {
  const entries = SKILL_ICON_INDEX.get(operatorName) || []
  const found = entries.find((item) => item?.skillname === skillName && item?.skillIcon)
  return found ? `/building_skill/${encodeURIComponent(found.skillIcon)}.webp` : null
}

function stripRichTags(text) {
  if (typeof text !== 'string') return ''
  return text.replace(/<[@$][^>]+>/g, '').replace(/<\/>/g, '')
}

function progressionLabel(op) {
  if ([0, 1, 2].includes(op?.phase) && Number.isInteger(op?.level)) {
    const phaseText = ['精零', '精一', '精二'][op.phase]
    return `${phaseText} Lv.${op.level}`
  }
  return ''
}

function moodPresentation(op) {
  const value = op?.mood
  if (value === null || value === undefined) {
    return {
      known: false,
      value: null,
      text: '未知',
      percent: 0,
      tone: 'unknown',
      exhausted: false
    }
  }
  const clamped = Math.max(0, Math.min(24, value))
  const exhausted = clamped <= 0
  const tone = exhausted ? 'exhausted' : clamped < 8 ? 'warn' : 'good'
  return {
    known: true,
    value: clamped,
    text: `${clamped.toFixed(1)} / 24`,
    percent: Math.round((clamped / 24) * 100),
    tone,
    exhausted
  }
}

function formatCycleDuration(seconds) {
  if (!Number.isFinite(seconds) || seconds <= 0) return '—'
  const totalMinutes = Math.round(seconds / 60)
  const hours = Math.floor(totalMinutes / 60)
  const mins = totalMinutes % 60
  if (hours && mins) return `${hours}小时${String(mins).padStart(2, '0')}分`
  if (hours) return `${hours}小时00分`
  return `${mins}分钟`
}

/**
 * 将后端 base 快照装配为 RIIC AppConfig，供 recruitmentEfficiency / currentMoraleRates / globalContext 直接求值。
 */
function buildAppConfigFromBase(base) {
  const config = createDefaultConfig()
  config.facilities.office = base.office_level || 3
  config.facilities.dormitories = [...(base.dorm_levels || [5, 5, 5, 5])]
  config.rooms = []
  config.controlOperatorIds = []
  config.facilityOperatorIds.office = []
  config.facilityOperatorIds.reception = []
  config.facilityOperatorIds.workshop = []
  config.facilityOperatorIds.training = []
  config.facilityOperatorIds.recycle = []
  config.facilityOperatorIds.dormitories = [[], [], [], []]

  const inventoryEntries = []
  const zeroIds = new Set()
  const moraleMap = {}

  for (const room of base.rooms || []) {
    const charIds = []
    for (const op of room.operators || []) {
      const record = OPERATORS_BY_NAME.get(op.name)
      if (!record) continue
      charIds.push(record.charId)
      if ([0, 1, 2].includes(op.phase) && Number.isInteger(op.level)) {
        inventoryEntries.push({
          operator: op.name,
          elitePhase: op.phase,
          level: op.level
        })
      }
      const mood = op.mood ?? 24
      moraleMap[record.charId] = mood
      if (room.room_type !== 'dormitory' && op.mood !== null && op.mood <= 0) {
        zeroIds.add(record.charId)
      }
    }

    if (['manufacture', 'trading', 'power'].includes(room.room_type)) {
      const outRoom = createRoom(room.room, room.room_type)
      outRoom.level = Math.min(3, Math.max(1, room.level || 3))
      outRoom.operatorIds = charIds
      outRoom.operatorCount = charIds.length
      outRoom.powerStaffed = charIds.length > 0
      config.rooms.push(outRoom)
    } else if (room.room_type === 'control') {
      config.controlOperatorIds = charIds
      config.facilities.central = Math.min(5, Math.max(1, room.level || 5))
    } else if (room.room_type === 'office') {
      config.facilityOperatorIds.office = charIds
    } else if (room.room_type === 'reception') {
      config.facilityOperatorIds.reception = charIds
      config.facilities.reception = Math.min(3, Math.max(1, room.level || 3))
    } else if (room.room_type === 'workshop') {
      config.facilityOperatorIds.workshop = charIds
      config.facilities.workshop = Math.min(3, Math.max(1, room.level || 3))
    } else if (room.room_type === 'training') {
      config.facilityOperatorIds.training = charIds
      config.facilities.training = Math.min(3, Math.max(1, room.level || 3))
    } else if (room.room_type === 'recycle') {
      config.facilityOperatorIds.recycle = charIds
      config.facilities.recycle = Math.min(3, Math.max(1, room.level || 3))
    } else if (room.room_type === 'dormitory') {
      const idx = Number(room.room.split('_')[1]) - 1
      if (idx >= 0 && idx < 4) {
        config.facilityOperatorIds.dormitories[idx] = charIds
      }
    }
  }

  config.dormitoryOccupantCount = config.facilityOperatorIds.dormitories.reduce(
    (sum, ids) => sum + ids.length,
    0
  )
  config.operatorMorale = moraleMap
  config.zeroMoraleOperatorIds = [...zeroIds]

  if (inventoryEntries.length) {
    const compiled = compileOperatorInventory(inventoryEntries)
    if (compiled.valid && compiled.operators.length) {
      config.operatorRecords = inventoryOperatorRecords(compiled)
    }
  }
  return config
}

function explainHireSkill(skill, config, globalContext, working) {
  const fixedMatch = skill.description.match(/^进驻人力办公室时，人脉资源的联络速度\+([\d.]+)%/)
  const baseBonus = Number(fixedMatch?.[1] ?? 0)
  let extraBonus = 0
  let extraNote = ''

  switch (skill.buffId) {
    case 'hire_spd_cost&extra[000]':
      extraBonus = Math.max(0, config.facilities.office - 1) * 10
      extraNote = `额外公招位 ×${Math.max(0, config.facilities.office - 1)}（+${extraBonus}%）`
      break
    case 'hire_spd_dorm&lv[000]':
    case 'hire_spd_dorm&lv[010]': {
      const sumLv = config.facilities.dormitories.reduce((sum, lv) => sum + lv, 0)
      const mult = skill.buffId === 'hire_spd_dorm&lv[010]' ? 2 : 1
      extraBonus = sumLv * mult
      extraNote = `宿舍总等级 ${sumLv} 级（+${extraBonus}%）`
      break
    }
    case 'hire_spd_tag[000]': {
      const count = Math.min(5, globalContext.eliteFacilities)
      extraBonus = count * 4
      extraNote =
        count > 0 ? `精英干员进驻 ${count} 间设施（+${extraBonus}%）` : '其他设施暂无精英干员进驻'
      break
    }
    case 'hire_spd_cost&char[001]':
      if (config.controlOperatorIds.includes('char_1045_svash2') && working('char_1045_svash2')) {
        extraBonus = 10
        extraNote = '凛御银灰在中枢（+10%）'
      } else {
        extraNote = '凛御银灰的中枢加成未生效'
      }
      break
    case 'hire_spd_blitz[000]': {
      const control = config.controlOperatorIds
      const intelligence =
        control.includes('char_456_ash') &&
        working('char_456_ash') &&
        hasOperatorSkill(config, 'char_456_ash', 'control_mp_bd[000]')
          ? control.filter((peer) => {
              const op = operatorFor(config, peer)
              return op && matchesRiicIdentity(op, 'teamId', 'rainbow')
            }).length
          : 0
      const drink = globalContext.ursuSpecialDrink
      extraBonus = (intelligence + drink) * 5
      if (extraBonus > 0) {
        extraNote = `情报/特饮 ${intelligence + drink} 点（+${extraBonus}%）`
      }
      break
    }
    default:
      break
  }

  let sideEffect = ''
  if (skill.description.includes('会客室线索搜集速度')) {
    const extraSlots = Math.max(0, config.facilities.office - 1)
    if (extraSlots > 0) sideEffect = `会客线索 +${extraSlots * 5}%`
  } else if (skill.description.includes('黑钢国际')) {
    sideEffect = '黑钢国际线索倾向'
  } else if (skill.description.includes('乌萨斯学生自治团')) {
    sideEffect = '乌萨斯线索倾向'
  } else if (skill.description.includes('格拉斯哥帮')) {
    sideEffect = '格拉斯哥线索倾向'
  } else if (skill.description.includes('人间烟火')) {
    sideEffect = `人间烟火 +${Math.max(0, config.facilities.office - 1) * 10}`
  } else if (skill.description.includes('记忆碎片')) {
    sideEffect = `记忆碎片/感知信息 +${Math.max(0, config.facilities.office - 1) * 10}`
  } else if (skill.description.includes('无声共鸣')) {
    sideEffect = `无声共鸣 +${Math.max(0, config.facilities.office - 1) * 15}`
  }

  return {
    name: skill.name,
    iconUrl: skillIconUrl(operatorFor(config, skill.charId)?.name || '', skill.name),
    bonusPercent: baseBonus + extraBonus,
    baseBonus,
    extraBonus,
    extraNote,
    sideEffect,
    description: stripRichTags(skill.description)
  }
}

/**
 * 综合计算当前基建对公开招募的影响：
 * - 人力办公室在岗干员（联络速度、技能图标、心情、消耗速率、预计还能工作时长、跨体系副产出）
 * - 跨设施联动干员（中枢联络加速、中枢心情减耗、凯尔希精干联动、初雪/银灰联动、闪击联动）
 * - 宿舍休整候补干员（排班表办公室主力/替班或正在宿舍恢复心情的联络干员）
 */
export function evaluateRecruitmentBase(rawBase, officeStatus = null) {
  const base = normalizeBaseStaffing(rawBase)
  const sourceMeta = SOURCE_LABELS[base.source] || SOURCE_LABELS.none
  const config = buildAppConfigFromBase(base)
  const globalContext = buildRiicGlobalContext(config)
  const moraleRates = currentMoraleRates(config)

  const working = (charId) =>
    !config.zeroMoraleOperatorIds.includes(charId) && (config.operatorMorale[charId] ?? 24) > 0

  const roomMap = new Map(base.rooms.map((room) => [room.room, room]))
  const officeRoom = roomMap.get('contact') || null
  const controlRoom = roomMap.get('central') || null
  const refreshFull = officeStatus?.full === true

  // 1. 办公室自身倍率（1.00 基础 + 在岗 5% + HIRE 技能，由 incomeRecruitment 计算）
  const officeBaseMultiplier = recruitmentEfficiency(config)
  const officeOccupied = (officeRoom?.operators?.length ?? 0) > 0
  const officeBonusWithoutControl = officeOccupied
    ? Math.max(0, Math.round((officeBaseMultiplier - 1) * 100))
    : 0

  // 2. 控制中枢对办公室联络速度的直接加成（琴柳 / 八幡海铃 / 焰狐龙梓兰）
  let controlSpeedBonus = 0
  let maxTenBonusProvider = null
  const synergyOperators = []
  const seenSynergy = new Set()

  const findRoomOp = (room, name) => room?.operators?.find((op) => op.name === name) || null

  if (controlRoom && officeOccupied) {
    for (const op of controlRoom.operators) {
      const record = OPERATORS_BY_NAME.get(op.name)
      if (!record) continue
      const mood = moodPresentation(op)
      const isAwake = !mood.exhausted
      const activeRecord = operatorFor(config, record.charId)
      const controlSkills = (activeRecord?.skills || []).filter((s) => s.roomType === 'CONTROL')

      // 琴柳：感染力（办公室自身加成 < 30% 时额外 +20%，全局唯一）
      const saileachSkill = controlSkills.find((s) => s.buffId === 'control_hire_spd[000]')
      if (saileachSkill) {
        const triggered = isAwake && officeBonusWithoutControl < 30
        if (triggered) controlSpeedBonus += 20
        synergyOperators.push({
          key: `control:${op.name}`,
          name: op.name,
          avatar: avatarUrl(op.name),
          room: controlRoom.room,
          roomLabel: controlRoom.label,
          progression: progressionLabel(op),
          mood,
          skillName: saileachSkill.name,
          skillIcon: skillIconUrl(op.name, saileachSkill.name),
          effectBadge: triggered
            ? '联络速度 +20%'
            : !isAwake
              ? '心情耗尽，技能未生效'
              : '联络加成已达 30%',
          effectTone: triggered ? 'accent' : 'muted',
          kind: 'speed',
          value: triggered ? 20 : 0,
          active: triggered,
          detail: triggered
            ? `办公室联络加成为 ${officeBonusWithoutControl}%，低于 30%，额外提升 20%`
            : !isAwake
              ? '控制中枢驻员注意力涣散'
              : `办公室联络加成为 ${officeBonusWithoutControl}%，已达 30%，「感染力」不再生效`
        })
        seenSynergy.add(op.name)
      }

      // 八幡海铃 / 焰狐龙梓兰：联络速度 +10%（同种效果取最高）
      const tenSkill = controlSkills.find(
        (s) => s.buffId === 'control_hire_spd&bd[000]' || s.buffId === 'control_hire_spd_all[000]'
      )
      if (tenSkill) {
        const triggered = isAwake && !maxTenBonusProvider
        if (triggered) {
          maxTenBonusProvider = op.name
          controlSpeedBonus += 10
        }
        synergyOperators.push({
          key: `control:${op.name}`,
          name: op.name,
          avatar: avatarUrl(op.name),
          room: controlRoom.room,
          roomLabel: controlRoom.label,
          progression: progressionLabel(op),
          mood,
          skillName: tenSkill.name,
          skillIcon: skillIconUrl(op.name, tenSkill.name),
          effectBadge: !isAwake
            ? '心情耗尽，技能未生效'
            : triggered
              ? '联络速度 +10%'
              : '同类加成不叠加',
          effectTone: triggered ? 'accent' : 'muted',
          kind: 'speed',
          value: triggered ? 10 : 0,
          active: triggered,
          detail: triggered
            ? '进驻控制中枢后，人力办公室联络速度提升 10%'
            : !isAwake
              ? '控制中枢驻员注意力涣散'
              : `与${maxTenBonusProvider}的同类加成只取最高值`
        })
        seenSynergy.add(op.name)
      }
    }
  }

  // 3. 办公室在岗干员的跨设施条件联动提供者
  const officeActiveIds = config.facilityOperatorIds.office.filter(working)

  // 3a. 圣聆初雪 + 控制中枢 凛御银灰
  if (
    officeActiveIds.includes('char_1046_sbell2') &&
    hasOperatorSkill(config, 'char_1046_sbell2', 'hire_spd_cost&char[001]') &&
    controlRoom
  ) {
    const silverAshOp = findRoomOp(controlRoom, '凛御银灰')
    if (silverAshOp && !seenSynergy.has('凛御银灰')) {
      const mood = moodPresentation(silverAshOp)
      const active = !mood.exhausted
      synergyOperators.push({
        key: 'synergy:凛御银灰',
        name: '凛御银灰',
        avatar: avatarUrl('凛御银灰'),
        room: controlRoom.room,
        roomLabel: controlRoom.label,
        progression: progressionLabel(silverAshOp),
        mood,
        skillName: '雪境归心联动',
        skillIcon: skillIconUrl('圣聆初雪', '雪境归心'),
        effectBadge: active ? '联络速度 +10%' : '心情耗尽，技能未生效',
        effectTone: active ? 'accent' : 'muted',
        kind: 'enabler',
        value: active ? 10 : 0,
        active,
        detail: active
          ? '进驻控制中枢后，圣聆初雪的「雪境归心」使联络速度额外提升 10%'
          : '凛御银灰注意力涣散，联动暂停'
      })
      seenSynergy.add('凛御银灰')
    }
  }

  // 3b. 凯尔希·思衡托 + 各设施罗德岛精英干员（最多 5 间设施，每间 +4%）
  if (
    officeActiveIds.includes('char_1052_kalts2') &&
    hasOperatorSkill(config, 'char_1052_kalts2', 'hire_spd_tag[000]')
  ) {
    let countedRooms = 0
    for (const room of base.rooms) {
      const eliteMember = room.operators.find((op) => {
        const rec = OPERATORS_BY_NAME.get(op.name)
        return rec && matchesRiicIdentity(rec, 'groupId', 'elite')
      })
      if (!eliteMember || eliteMember.name === '凯尔希·思衡托') continue
      countedRooms += 1
      const withinCap = countedRooms <= 5
      if (!seenSynergy.has(`${room.room}:${eliteMember.name}`)) {
        const mood = moodPresentation(eliteMember)
        synergyOperators.push({
          key: `elite:${room.room}:${eliteMember.name}`,
          name: eliteMember.name,
          avatar: avatarUrl(eliteMember.name),
          room: room.room,
          roomLabel: room.label,
          progression: progressionLabel(eliteMember),
          mood,
          skillName: '精英干员联动',
          skillIcon: skillIconUrl('凯尔希·思衡托', '“泰拉的方舟”'),
          effectBadge: withinCap ? '联络速度 +4%' : '已达 5 间上限',
          effectTone: withinCap ? 'accent' : 'muted',
          kind: 'enabler',
          value: withinCap ? 4 : 0,
          active: withinCap,
          detail: withinCap
            ? `进驻${room.label}，为凯尔希·思衡托提供联络加成（第 ${countedRooms} 间，最多 5 间）`
            : '已有 5 间设施提供加成，已达上限'
        })
        seenSynergy.add(`${room.room}:${eliteMember.name}`)
      }
    }
  }

  // 3c. 闪击 + 控制中枢 灰烬/彩虹小队 与 战车/乌萨斯学生自治团
  if (
    officeActiveIds.includes('char_457_blitz') &&
    hasOperatorSkill(config, 'char_457_blitz', 'hire_spd_blitz[000]') &&
    controlRoom
  ) {
    for (const providerName of ['灰烬', '战车']) {
      const providerOp = findRoomOp(controlRoom, providerName)
      if (!providerOp || seenSynergy.has(providerName)) continue
      const mood = moodPresentation(providerOp)
      const isAsh = providerName === '灰烬'
      const active =
        !mood.exhausted &&
        hasOperatorSkill(
          config,
          isAsh ? 'char_456_ash' : 'char_459_tachak',
          isAsh ? 'control_mp_bd[000]' : 'control_mp_bd[010]'
        )
      const count = active
        ? isAsh
          ? config.controlOperatorIds.filter((id) => {
              const rec = operatorFor(config, id)
              return rec && matchesRiicIdentity(rec, 'teamId', 'rainbow')
            }).length
          : globalContext.ursuSpecialDrink
        : 0
      if (count > 0 || providerOp) {
        synergyOperators.push({
          key: `blitz:${providerName}`,
          name: providerName,
          avatar: avatarUrl(providerName),
          room: controlRoom.room,
          roomLabel: controlRoom.label,
          progression: progressionLabel(providerOp),
          mood,
          skillName: isAsh ? '情报储备' : '乌萨斯特饮',
          skillIcon: skillIconUrl(providerName, isAsh ? '情报储备' : '乌萨斯特饮'),
          effectBadge: count > 0 ? `联络速度 +${count * 5}%` : '未触发加成',
          effectTone: count > 0 ? 'accent' : 'muted',
          kind: 'enabler',
          value: count * 5,
          active: count > 0,
          detail:
            count > 0
              ? `提供 ${count} 点${isAsh ? '情报储备' : '乌萨斯特饮'}，使闪击在办公室的联络速度提升 ${count * 5}%`
              : '未满足控制中枢技能的生效条件'
        })
        seenSynergy.add(providerName)
      }
    }
  }

  // 4. 控制中枢对办公室心情消耗的专项减免干员（玛恩纳 / 维什戴尔 / 重岳）
  if (controlRoom && officeOccupied) {
    const awakeControl = controlRoom.operators.filter((op) => !moodPresentation(op).exhausted)
    const smileCount = awakeControl.reduce((sum, op) => {
      const rec = OPERATORS_BY_NAME.get(op.name)
      const activeRec = rec ? operatorFor(config, rec.charId) : null
      return (
        sum +
        (activeRec?.skills || []).filter(
          (s) => s.roomType === 'CONTROL' && EXTENDABLE_SMILE_SKILLS.has(s.name)
        ).length
      )
    }, 0)

    const moodProviders = []
    const mlynarOp = findRoomOp(controlRoom, '玛恩纳')
    if (
      mlynarOp &&
      !moodPresentation(mlynarOp).exhausted &&
      hasOperatorSkill(config, 'char_4064_mlynar', 'control_mp_lonely[000]')
    ) {
      const val = Number((0.1 + smileCount * 0.05).toFixed(2))
      moodProviders.push({
        op: mlynarOp,
        skillName: '公事公办',
        value: val,
        detail: `办公室干员每小时少消耗 0.10 点心情。中枢另有 ${smileCount} 个相关技能，每小时额外减少 ${(smileCount * 0.05).toFixed(2)} 点`
      })
    }
    const wisadelOp = findRoomOp(controlRoom, '维什戴尔')
    if (
      wisadelOp &&
      !moodPresentation(wisadelOp).exhausted &&
      hasOperatorSkill(config, 'char_1035_wisdel', 'control_mp_expand_double[000]')
    ) {
      const theresaAwake = awakeControl.some((op) => op.name === '魔王')
      const val = theresaAwake ? 0.2 : 0.1
      moodProviders.push({
        op: wisadelOp,
        skillName: '巴别塔之帜',
        value: val,
        detail: theresaAwake
          ? '与魔王同驻控制中枢，使办公室驻员心情消耗 -0.20/h'
          : '进驻控制中枢，使办公室驻员心情消耗 -0.10/h'
      })
    }
    const chongyueOp = findRoomOp(controlRoom, '重岳')
    if (
      chongyueOp &&
      !moodPresentation(chongyueOp).exhausted &&
      hasOperatorSkill(config, 'char_2024_chyue', 'control_mp_bd_cost_expand[000]')
    ) {
      const val = Number((0.05 + Math.floor(globalContext.worldlyFireworks / 20) * 0.05).toFixed(2))
      moodProviders.push({
        op: chongyueOp,
        skillName: '孤光共照',
        value: val,
        detail: `当前人间烟火 ${globalContext.worldlyFireworks} 点，使办公室驻员心情消耗 -${val.toFixed(2)}/h`
      })
    }

    moodProviders.sort((a, b) => b.value - a.value)
    moodProviders.forEach((item, index) => {
      if (seenSynergy.has(item.op.name)) return
      const winning = index === 0
      synergyOperators.push({
        key: `mood:${item.op.name}`,
        name: item.op.name,
        avatar: avatarUrl(item.op.name),
        room: controlRoom.room,
        roomLabel: controlRoom.label,
        progression: progressionLabel(item.op),
        mood: moodPresentation(item.op),
        skillName: item.skillName,
        skillIcon: skillIconUrl(item.op.name, item.skillName),
        effectBadge: winning ? `办公室心情消耗 -${item.value.toFixed(2)}/h` : '同类效果只取最高值',
        effectTone: winning ? 'info' : 'muted',
        kind: 'mood',
        value: winning ? item.value : 0,
        active: winning,
        detail: winning ? item.detail : `${item.detail}（已有更高的同类加成，本项不生效）`
      })
      seenSynergy.add(item.op.name)
    })
  }

  // 5. 组装人力办公室驻员详情卡片
  const officeNames = new Set()
  const officeOperators = (officeRoom?.operators || []).map((op) => {
    officeNames.add(op.name)
    const record = OPERATORS_BY_NAME.get(op.name)
    const activeRecord = record ? operatorFor(config, record.charId) : null
    const mood = moodPresentation(op)
    const isAwake = !mood.exhausted
    const hireSkills = isAwake
      ? (activeRecord?.skills || [])
          .filter((s) => s.roomType === 'HIRE')
          .map((s) =>
            explainHireSkill({ ...s, charId: record.charId }, config, globalContext, working)
          )
      : []

    const staffingBonus = isAwake ? 5 : 0
    const skillBonus = hireSkills.reduce((sum, s) => sum + s.bonusPercent, 0)
    const personalBonus = staffingBonus + skillBonus

    let engineRate = record ? moraleRates.rates[record.charId] : null
    // 雪绒「救援队·保证体力」额外招募位超过 1 个时，补足第二个额外招募位的 -0.1/h
    if (
      typeof engineRate === 'number' &&
      record?.charId === 'char_466_qanik' &&
      hasOperatorSkill(config, 'char_466_qanik', 'hire_spd_cost&clue[000]') &&
      config.facilities.office > 2
    ) {
      engineRate = Number((engineRate - (config.facilities.office - 2) * 0.1).toFixed(2))
    }

    const effectiveRate = refreshFull
      ? 0
      : !isAwake
        ? 0
        : (op.depletion_rate ?? (typeof engineRate === 'number' ? Math.max(0, engineRate) : null))

    const remainingHours =
      !refreshFull &&
      isAwake &&
      mood.known &&
      typeof effectiveRate === 'number' &&
      effectiveRate > 0.01
        ? mood.value / effectiveRate
        : null

    let rateLabel = '心情消耗未知'
    if (refreshFull) {
      rateLabel = '刷新次数已满，暂停消耗心情'
    } else if (!isAwake) {
      rateLabel = '注意力涣散 · 技能失效'
    } else if (typeof effectiveRate === 'number') {
      rateLabel =
        effectiveRate <= 0
          ? '0.00/h（免消耗）'
          : `-${effectiveRate.toFixed(2)}/h${op.depletion_rate ? '（实测）' : '（推算）'}`
    }

    const sideEffects = hireSkills.map((s) => s.sideEffect).filter(Boolean)

    return {
      name: op.name,
      avatar: avatarUrl(op.name),
      roomLabel: officeRoom.label || '人力办公室',
      officeLevel: base.office_level,
      progression: progressionLabel(op),
      progressionAssumed: !base.progression_available || op.phase === null,
      mood,
      moodObservedAt: op.mood_observed_at,
      rateLabel,
      effectiveRate,
      remainingHours,
      remainingText:
        remainingHours !== null ? `预计还能工作 ${remainingHours.toFixed(1)} 小时` : '',
      staffingBonus,
      skillBonus,
      personalBonus,
      skills: hireSkills,
      sideEffects
    }
  })

  // 6. 办公室轮班干员。未在房间名单中出现，不能单凭排班推断为空闲。
  const restingOperators = []
  const plannedPrimaries = new Set(base.office_plan?.primaries || [])
  const plannedReplacements = new Set(base.office_plan?.replacements || [])
  const roleLabel = (name) =>
    plannedPrimaries.has(name)
      ? '办公室主力干员'
      : plannedReplacements.has(name)
        ? '办公室替班干员'
        : '办公室干员'
  const idleOperators = base.idle_office_operators.map((op) => ({
    key: `idle:${op.name}`,
    name: op.name,
    avatar: avatarUrl(op.name),
    roomLabel: '未进驻',
    roleLabel: roleLabel(op.name),
    mood: moodPresentation(op)
  }))
  for (const room of base.rooms) {
    if (room.room_type !== 'dormitory') continue
    for (const op of room.operators) {
      if (officeNames.has(op.name)) continue
      const record = OPERATORS_BY_NAME.get(op.name)
      const activeRecord = record ? operatorFor(config, record.charId) : null
      const hireSkill = (activeRecord?.skills || []).find((s) => s.roomType === 'HIRE')
      const isPlannedPrimary = plannedPrimaries.has(op.name)
      const isPlannedReplacement = plannedReplacements.has(op.name)
      const mood = moodPresentation(op)
      if (
        !isPlannedPrimary &&
        !isPlannedReplacement &&
        !(hireSkill && (!mood.known || mood.value < 24))
      ) {
        continue
      }
      restingOperators.push({
        key: `dorm:${room.room}:${op.name}`,
        name: op.name,
        avatar: avatarUrl(op.name),
        roomLabel: room.label,
        roleLabel: roleLabel(op.name),
        mood,
        skillName: hireSkill?.name || '',
        skillIcon: hireSkill ? skillIconUrl(op.name, hireSkill.name) : null
      })
    }
  }

  // 7. 控制中枢基础全员心情减耗摘要（每名非涣散中枢干员 -0.05/h）
  const awakeControlOperators = (controlRoom?.operators || [])
    .filter((op) => !moodPresentation(op).exhausted)
    .map((op) => ({
      name: op.name,
      avatar: avatarUrl(op.name),
      mood: moodPresentation(op)
    }))
  const controlAuraReduction = Number((awakeControlOperators.length * 0.05).toFixed(2))

  // 8. 总效率与单次恢复周期
  const totalBonusPercent = officeOccupied ? officeBonusWithoutControl + controlSpeedBonus : 0
  const totalEfficiencyPercent = officeOccupied ? 100 + totalBonusPercent : 0
  const cycleSeconds =
    totalEfficiencyPercent > 0 ? Math.round((12 * 3600) / (totalEfficiencyPercent / 100)) : null
  const savedSeconds = cycleSeconds !== null ? Math.max(0, 12 * 3600 - cycleSeconds) : null

  return {
    source: base.source,
    sourceMeta,
    observedAt: base.observed_at,
    progressionAvailable: base.progression_available,
    officeLevel: base.office_level,
    officeOccupied,
    refreshFull,
    totalEfficiencyPercent,
    totalBonusPercent,
    officeBonusWithoutControl,
    controlSpeedBonus,
    cycleSeconds,
    cycleText: cycleSeconds !== null ? formatCycleDuration(cycleSeconds) : '暂停恢复',
    savedText: savedSeconds !== null && savedSeconds >= 60 ? formatCycleDuration(savedSeconds) : '',
    officeOperators,
    synergyOperators,
    restingOperators,
    idleOperators,
    controlAura: {
      count: awakeControlOperators.length,
      reductionPerHour: controlAuraReduction,
      operators: awakeControlOperators
    },
    expeditedPermit: base.expedited_permit,
    poolRoster: base.pool_roster
  }
}
