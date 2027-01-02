import { operatorFor } from './vendor/domain/operatorContext'
import { evaluateDormitoryRecovery } from './vendor/engine/dormitoryRecovery'
import { buildRiicGlobalContext } from './vendor/engine/globalContext'
import {
  eligibleSingleRecoveryTargets,
  hasSingleRecoverySkill
} from './vendor/engine/singleRecoveryEligibility'
import { isMowerDormFiller, MOWER_DORM_FILLER_NAME } from './vendor/scheduler/mowerDormFiller'

function fillerRecord(charId) {
  return {
    charId,
    name: MOWER_DORM_FILLER_NAME,
    appellation: '',
    rarity: 0,
    profession: '',
    isAlter: false,
    nationId: null,
    groupId: null,
    teamId: null,
    skills: []
  }
}

// 同一次设施求值固定了人员、技能、中枢资源和工作中的零心情名单。
// 填充干员按 0 心情估值。单体技能只可能优先选中排在前面的同为 0 心情的干员。
// 其余宿舍技能只区分疲劳和回满阈值。
function dormBands(config) {
  let key = ''
  for (const ids of config.facilityOperatorIds.dormitories) {
    for (const id of ids) {
      const mood = config.operatorMorale[id] ?? 24
      key += mood <= 0 ? '0' : mood <= 18 ? '1' : mood <= 20 ? '2' : mood < 24 - 1e-8 ? '3' : '4'
    }
  }
  return key
}

function fillerRates(config, warnings) {
  const rows = []
  const fillers = config.facilityOperatorIds.dormitories.flat().filter(isMowerDormFiller)
  if (!fillers.length) return []
  const projected = {
    ...config,
    operatorRecords: {
      ...config.operatorRecords,
      ...Object.fromEntries(fillers.map((id) => [id, fillerRecord(id)]))
    },
    operatorMorale: {
      ...config.operatorMorale,
      ...Object.fromEntries(fillers.map((id) => [id, 0]))
    }
  }
  const morale = new Map(Object.entries(projected.operatorMorale))
  const global = buildRiicGlobalContext(config)
  config.facilityOperatorIds.dormitories.forEach((ids, index) => {
    const occupants = ids.filter(isMowerDormFiller)
    if (!occupants.length) return
    const roomId = `dormitory_${index + 1}`
    const operators = ids.map((id) => operatorFor(projected, id)).filter(Boolean)
    const targets = new Map()
    for (const provider of operators.filter(hasSingleRecoverySkill)) {
      const candidates = eligibleSingleRecoveryTargets(
        operators,
        provider.charId,
        (id) => morale.get(id) ?? 24
      ).sort((a, b) => (morale.get(a.charId) ?? 24) - (morale.get(b.charId) ?? 24))
      if (candidates[0]) targets.set(provider.charId, candidates[0].charId)
    }
    const recovery = evaluateDormitoryRecovery(
      projected,
      index,
      morale,
      config.facilities.dormitories[index] * 1000,
      targets,
      false,
      global
    )
    for (const warning of recovery.unquantified) warnings.add(`${roomId}: ${warning}`)
    rows.push({ roomId, rates: occupants.map((id) => recovery.rates.get(id)) })
  })
  return rows
}

// 填充干员只在估值副本中视为持续待恢复，不修改真实心情、技能或排班。
export function createDormRecoveryObservation(warmupHours) {
  const rooms = new Map()
  const warnings = new Set()
  let previousEvaluation, previousBands, rows
  return {
    observe(config, start, end, evaluation) {
      const duration = Math.max(0, end - Math.max(start, warmupHours))
      if (!duration) return
      const bands = evaluation && dormBands(config)
      if (!evaluation || evaluation !== previousEvaluation || bands !== previousBands) {
        rows = fillerRates(config, warnings)
        previousEvaluation = evaluation
        previousBands = bands
      }
      for (const { roomId, rates } of rows) {
        const room = rooms.get(roomId) ?? { roomId, total: 0, bedHours: 0 }
        room.bedHours += rates.length * duration
        for (const rate of rates) {
          if (Number.isFinite(rate)) room.total += rate * duration
          else warnings.add(`${roomId}: 填充干员恢复速度未知`)
        }
        rooms.set(roomId, room)
      }
    },
    result(observedHours) {
      const days = observedHours / 24
      if (!(days > 0)) throw new Error('宿舍填充恢复量的统计时长无效')
      const rows = [...rooms.values()]
        .sort((a, b) => a.roomId.localeCompare(b.roomId))
        .map((room) => ({ ...room, daily: room.total / days }))
      const total = rows.reduce((sum, room) => sum + room.total, 0)
      return {
        model: 'neutral-filler-recovery-v1',
        total,
        daily: total / days,
        rooms: rows,
        partial: warnings.size > 0,
        warnings: [...warnings]
      }
    }
  }
}
