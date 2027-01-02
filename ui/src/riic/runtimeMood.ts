import { createDefaultConfig, createRoom } from './vendor/domain/defaults'
import { OPERATORS, type OperatorRecord } from './vendor/domain/operators'
import type { AppConfig } from './vendor/domain/types'
import { selectUnlockedSkills } from './vendor/domain/operatorInventory'
import { currentMoraleRates } from './vendor/engine/morale'
import { evaluateDormitoryRecovery } from './vendor/engine/dormitoryRecovery'
import { buildRiicGlobalContext, type RiicGlobalContext } from './vendor/engine/globalContext'
import {
  eligibleSingleRecoveryTargets,
  hasSingleRecoverySkill
} from './vendor/engine/singleRecoveryEligibility'
import { MORALE_SKILL_THRESHOLDS, MORALE_RATE_EPSILON } from './vendor/engine/moraleThresholds'
import { importMowerJson } from './vendor/workbench/compat/mowerJson'

const byName = new Map(OPERATORS.map((operator) => [operator.name, operator]))

type AutomaticTarget = {
  room: string
  target: string
  providerPosition: string
  targetPosition: string
}
type RecoveryTimer = { rate: number; baseline?: Record<string, number> }
type DormitoryInput = {
  rooms: Record<
    string,
    {
      singleRecipient?: string
      recoveryTimers?: Record<string, RecoveryTimer>
      pendingCharge?: boolean
    }
  >
  singleTargets?: Record<string, string>
  automaticTargets?: Record<string, AutomaticTarget>
  versions?: Record<string, number>
}

function automaticRoomRecipient(
  occupants: OperatorRecord[],
  providers: OperatorRecord[],
  mood: (id: string) => number,
  room = '',
  previous: Record<string, AutomaticTarget> = {},
  position: (id: string) => string = () => ''
) {
  const eligible = new Set<string>()
  const retained = new Set<string>()
  for (const provider of providers) {
    const cached = previous[provider.charId]
    const sameBeds =
      cached?.room === room &&
      cached.providerPosition === position(provider.charId) &&
      cached.targetPosition === position(cached.target)
    const candidates = eligibleSingleRecoveryTargets(occupants, provider.charId, (id) => {
      const value = mood(id)
      // A missing baseline alone cannot release a previously occupied single-target slot.
      return sameBeds && id === cached.target && Number.isNaN(value) ? 0 : value
    })
    for (const { charId } of candidates) {
      if (sameBeds && cached.target === charId) retained.add(charId)
      if (Number.isFinite(mood(charId))) eligible.add(charId)
    }
  }
  if (retained.size === 1) return [...retained][0]
  const ids = occupants.map((op) => op.charId).filter((id) => eligible.has(id))
  return ids.sort((a, b) => mood(a) - mood(b))[0]
}

function dormitoryRates(
  config: AppConfig,
  index: number,
  values: Map<string, number>,
  context: RiicGlobalContext,
  input: DormitoryInput,
  automaticTargets: Record<string, AutomaticTarget>
) {
  const room = `dormitory_${index + 1}`
  const records = config.operatorRecords!
  const occupants = config.facilityOperatorIds.dormitories[index].map((id) => records[id])
  const providers = occupants.filter(hasSingleRecoverySkill)
  const mood = (id: string) => values.get(id) ?? Number.NaN
  const position = (id: string) => {
    const slot = occupants.findIndex((operator) => operator.charId === id)
    return `${room}:${slot}:${input.versions?.[occupants[slot]?.name] ?? 0}`
  }
  const candidates = occupants.filter((operator) => {
    const value = mood(operator.charId)
    return (
      (Number.isNaN(value) || value < 24 - MORALE_RATE_EPSILON) &&
      !operator.skills.some((skill) => skill.buffId === 'dorm_recExcludeOther[000]') &&
      providers.some((provider) => provider !== operator)
    )
  })
  const observed = candidates.find(
    (operator) => operator.name === input.rooms[room].singleRecipient
  )
  const observedTargets = new Set(
    providers
      .map(
        (provider) =>
          candidates.find(
            (operator) =>
              operator !== provider && operator.name === input.singleTargets?.[provider.name]
          )?.charId
      )
      .filter((id): id is string => id !== undefined)
  )
  const target =
    observed?.charId ?? (observedTargets.size === 1 ? [...observedTargets][0] : undefined)

  const timers = input.rooms[room].recoveryTimers
  const evaluate = (
    singleRecipient: string | null,
    sources?: ReadonlyMap<string, string>,
    moods = values
  ) =>
    evaluateDormitoryRecovery(
      config,
      index,
      moods,
      config.facilities.dormitories[index] * 1000,
      sources,
      false,
      context,
      {
        pendingCharge: input.rooms[room].pendingCharge,
        singleRecipient
      }
    )
  // An unidentified timed resident may already have the room's only bonus.
  const released = occupants.some(
    (op) =>
      op.name === input.rooms[room].singleRecipient && mood(op.charId) >= 24 - MORALE_RATE_EPSILON
  )
  if (!providers.length || (!target && !released && candidates.some((op) => timers?.[op.name]))) {
    return evaluate(null)
  }

  const recipient =
    target ??
    automaticRoomRecipient(occupants, providers, mood, room, input.automaticTargets, position)
  if (!recipient) return evaluate(null)
  const sources = new Map<string, string>()
  for (const provider of providers) {
    if (provider.charId === recipient) continue
    if (!target) {
      automaticTargets[provider.charId] = {
        room,
        target: recipient,
        providerPosition: position(provider.charId),
        targetPosition: position(recipient)
      }
    } else if (input.singleTargets?.[provider.name] === records[recipient].name) {
      sources.set(provider.charId, recipient)
    }
  }
  // Retain a transferred target across later projections even if it has a timer.
  if (timers?.[records[recipient].name]) return evaluate(null)
  if (!Number.isFinite(mood(recipient))) {
    // Count the unfinished recipient for shared effects without publishing a rate for the missing baseline.
    return evaluate(null, undefined, new Map(values).set(recipient, 0))
  }
  // With no confirmed provider, compare all applicable bonuses for the same resident in one pass.
  return evaluate(recipient, sources.size ? sources : undefined)
}

// Project only the change since capture. The measured rate already includes the original bonuses.
function timedRecovery(
  config: AppConfig,
  index: number,
  values: Map<string, number>,
  context: RiicGlobalContext,
  room: DormitoryInput['rooms'][string],
  automaticTargets: Record<string, AutomaticTarget>
) {
  const baselines = new Map<
    string,
    { original: Map<string, number>; current: Map<string, number> }
  >()
  const roster = config.facilityOperatorIds.dormitories[index]
  const records = config.operatorRecords!
  const observed = room.singleRecipient && byName.get(room.singleRecipient)?.charId
  const current =
    observed && values.get(observed)! >= 24 - MORALE_RATE_EPSILON
      ? roster.map((id) => automaticTargets[id]?.target).find(Boolean)
      : observed
  const evaluate = (moods: Map<string, number>, recipient?: string, pendingCharge = false) =>
    evaluateDormitoryRecovery(
      config,
      index,
      moods,
      config.facilities.dormitories[index] * 1000,
      undefined,
      false,
      context,
      { pendingCharge, singleRecipient: recipient ?? null }
    ).rates
  return (id: string, timer: RecoveryTimer) => {
    const { baseline, rate } = timer
    if (!baseline) return rate
    const changed = roster.some((member) => {
      const before = baseline[records[member].name]
      const after = values.get(member)
      return (
        before !== undefined &&
        after !== undefined &&
        (before < 24 !== after < 24 ||
          (member === id && (before < 18 !== after < 18 || before < 20 !== after < 20)) ||
          (room.pendingCharge && records[member].name === '菲亚梅塔' && after >= 24))
      )
    })
    if (!changed) return rate
    const key = JSON.stringify(baseline)
    let pair = baselines.get(key)
    if (!pair) {
      const moods = new Map(values)
      for (const member of roster) {
        const initial = baseline[records[member].name]
        if (initial !== undefined) {
          // Use the same rising side of the skill threshold as the live projection.
          moods.set(
            member,
            initial === 18 || initial === 20 ? initial + MORALE_RATE_EPSILON * 2 : initial
          )
        }
      }
      pair = {
        original: evaluate(moods, observed),
        current: evaluate(values, current, room.pendingCharge)
      }
      baselines.set(key, pair)
    }
    return Math.max(0, rate + (pair.current.get(id)! - pair.original.get(id)!))
  }
}

// Only changes to work consumption or dormitory recovery require a new rate.
// Production efficiency thresholds alone do not change the mood forecast.
function rateThresholds(config: AppConfig, input: DormitoryInput) {
  const thresholds: Record<string, number[]> = {}
  for (const id of config.controlOperatorIds) {
    if (id === 'char_2023_ling' || id === 'char_2015_dusk') {
      thresholds[config.operatorRecords![id].name] = [12]
    }
  }
  for (const [index, ids] of config.facilityOperatorIds.dormitories.entries()) {
    const occupants = ids.map((id) => config.operatorRecords![id])
    const timers = input.rooms[`dormitory_${index + 1}`]?.recoveryTimers
    const fatigue = occupants.some((op) =>
      op.skills.some((skill) => skill.buffId.startsWith('dorm_rec_all&tired['))
    )
    for (const { name } of occupants) {
      if (fatigue || timers?.[name]?.baseline) thresholds[name] = [18, 20]
    }
  }
  return thresholds
}

// 共享运行时仅接收 JSON；嵌入式引擎没有浏览器的克隆 API。
if (typeof globalThis.structuredClone !== 'function') {
  globalThis.structuredClone = (value) => JSON.parse(JSON.stringify(value))
}

/** The backend supplies observed positions; the income engine owns all skill rules. */
export function rates(input: any) {
  const config = createDefaultConfig()
  config.rooms = []
  config.controlOperatorIds = []
  config.facilityOperatorIds.dormitories = [[], [], [], []]
  config.facilities.dormitories = [0, 0, 0, 0]
  Object.assign(config.facilities, {
    central: 0,
    office: 0,
    reception: 0,
    workshop: 0,
    training: 0,
    recycle: 0
  })
  config.operatorRecords = {}
  const participants = new Set<string>(Object.keys(input.moods))
  for (const room of Object.values(input.rooms) as any[]) {
    room.roster.forEach((name: string) => participants.add(name))
  }
  for (const name of participants) {
    const operator = byName.get(name)
    if (!operator) continue
    const stage = input.stages?.[name]
    config.operatorRecords[operator.charId] = stage
      ? { ...operator, skills: selectUnlockedSkills(operator, stage[0], stage[1]) }
      : operator
    config.operatorMorale[operator.charId] = Number.NaN
  }
  const names = new Map<string, string>()
  for (const [name, mood] of Object.entries(input.moods)) {
    const operator = byName.get(name)
    if (!operator || typeof mood !== 'number') continue
    names.set(operator.charId, name)
    config.operatorMorale[operator.charId] = mood
  }
  const ids = (roster: string[]) =>
    roster.map((name) => byName.get(name)?.charId).filter(Boolean) as string[]
  const unknown = new Set<string>()
  for (const [key, room] of Object.entries(input.rooms) as [string, any][]) {
    const roster = ids(room.roster)
    if (key === 'central') {
      config.controlOperatorIds = roster
      config.facilities.central = room.level ?? 5
    } else if (key.startsWith('dormitory_')) {
      const index = Number(key.split('_')[1]) - 1
      config.facilityOperatorIds.dormitories[index] = roster
      config.facilities.dormitories[index] = room.level ?? 5
    } else if (['meeting', 'contact', 'recycle', 'train', 'factory'].includes(key)) {
      const mapped = {
        meeting: 'reception',
        contact: 'office',
        recycle: 'recycle',
        train: 'training',
        factory: 'workshop'
      }[key]!
      ;(config.facilityOperatorIds as any)[mapped] = roster
      ;(config.facilities as any)[mapped] = room.level ?? 3
    } else {
      const type =
        (
          { 制造站: 'manufacture', 贸易站: 'trading', 发电站: 'power', trade: 'trading' } as Record<
            string,
            string
          >
        )[room.facility] ?? room.facility
      if (!['manufacture', 'trading', 'power'].includes(type)) {
        roster.forEach((id) => unknown.add(id))
        continue
      }
      const output = createRoom(key, type)
      Object.assign(output, {
        operatorIds: roster,
        operatorCount: roster.length,
        level: room.level ?? 3,
        product: room.product ?? 'gold'
      })
      config.rooms.push(output)
    }
  }
  config.dormitoryOccupantCount = config.facilityOperatorIds.dormitories.flat().length
  config.efficiencyResources.trainingOperatorIds = [...config.facilityOperatorIds.training]
  const resting = new Set(config.facilityOperatorIds.dormitories.flat())
  config.zeroMoraleOperatorIds = Object.entries(config.operatorMorale)
    .filter(([id, mood]) => !resting.has(id) && mood <= 0)
    .map(([id]) => id)
  let result = currentMoraleRates(config)
  let adjusted = false
  for (const [id, mood] of Object.entries(config.operatorMorale)) {
    if (
      MORALE_SKILL_THRESHOLDS.some((threshold) => Math.abs(mood - threshold) < MORALE_RATE_EPSILON)
    ) {
      const updated =
        mood + (resting.has(id) ? 1 : -Math.sign(result.rates[id] ?? 0)) * MORALE_RATE_EPSILON * 2
      config.operatorMorale[id] = updated
      adjusted ||= updated !== mood
    }
  }
  if (adjusted) result = currentMoraleRates(config)
  const values = new Map(Object.entries(config.operatorMorale))
  const automaticTargets: Record<string, AutomaticTarget> = {}
  let recoveryContext: RiicGlobalContext | undefined
  for (let index = 0; index < 4; index++) {
    if (!config.facilities.dormitories[index]) continue
    recoveryContext ??= buildRiicGlobalContext(config, undefined, values)
    const recovery = dormitoryRates(config, index, values, recoveryContext, input, automaticTargets)
    const room = input.rooms[`dormitory_${index + 1}`]
    const timers = room.recoveryTimers
    const measured =
      timers && timedRecovery(config, index, values, recoveryContext, room, automaticTargets)
    for (const [id, rate] of recovery.rates) {
      const name = names.get(id)
      const timer = name && input.moods[name] < 24 ? timers?.[name] : undefined
      result.rates[id] = -(timer ? measured(id, timer) : rate)
    }
    result.unquantified.push(...recovery.unquantified)
  }
  return {
    rates: Object.fromEntries(
      [...names].map(([id, name]) => [name, unknown.has(id) ? null : (result.rates[id] ?? 0)])
    ),
    unquantified: result.unquantified,
    thresholds: [0, ...MORALE_SKILL_THRESHOLDS, 24],
    rateThresholds: rateThresholds(config, input),
    automaticTargets
  }
}

;(globalThis as any).mowerMoodRates = (payload: string) =>
  JSON.stringify(rates(JSON.parse(payload)))
;(globalThis as any).mowerFacilityLevels = (payload: string) =>
  JSON.stringify(
    Object.fromEntries(
      Object.entries(importMowerJson(payload).mainPlan.facilities).map(([room, facility]) => [
        room,
        facility.level
      ])
    )
  )
