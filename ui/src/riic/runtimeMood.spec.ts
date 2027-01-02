import { afterEach, describe, expect, it, vi } from 'vitest'
import * as morale from './vendor/engine/morale'
import * as globalContext from './vendor/engine/globalContext'
import { OPERATORS } from './vendor/domain/operators'
import { rates } from './runtimeMood'

afterEach(() => vi.restoreAllMocks())

function working(mood: number) {
  return {
    moods: { 阿米娅: mood, 桃金娘: 24 },
    rooms: {
      central: { roster: ['阿米娅'], level: 5 },
      room_1_1: { roster: ['桃金娘'], facility: 'trade', level: 3 }
    }
  }
}

describe('runtime mood preparation', () => {
  it('reports rate boundaries for the active skills and measured timers only', () => {
    const input = {
      moods: { 令: 14, 夕: 8, 刺玫: 24, 芬: 12, 香草: 22, 桃金娘: 19 },
      rooms: {
        central: { roster: ['令', '夕'], level: 5 },
        dormitory_1: { roster: ['刺玫', '芬'], level: 5 },
        dormitory_2: {
          roster: ['香草'],
          level: 5,
          recoveryTimers: { 香草: { rate: 4, baseline: { 香草: 16 } } }
        },
        room_1_1: { roster: ['桃金娘'], facility: 'trade', level: 3 }
      }
    }
    expect(rates(input).rateThresholds).toEqual({
      令: [12],
      夕: [12],
      刺玫: [18, 20],
      芬: [18, 20],
      香草: [18, 20]
    })
    expect(rates({ ...input, stages: { 刺玫: [0, 1] } }).rateThresholds).toEqual({
      令: [12],
      夕: [12],
      香草: [18, 20]
    })
  })

  it('evaluates work rates once when no threshold adjustment changes mood', () => {
    const calculate = vi.spyOn(morale, 'currentMoraleRates')
    const prepare = vi.spyOn(globalContext, 'buildRiicGlobalContext')
    const input = working(13)
    const before = JSON.stringify(input)
    const result = rates(input)
    expect(result.rates['桃金娘']).toBeCloseTo(0.7)
    expect(calculate).toHaveBeenCalledTimes(1)
    expect(prepare).not.toHaveBeenCalled()
    expect(JSON.stringify(input)).toBe(before)
  })

  it('recalculates after a directional adjustment at a skill threshold', () => {
    const calculate = vi.spyOn(morale, 'currentMoraleRates')
    const input = working(12)
    const before = JSON.stringify(input)
    expect(rates(input).rates['桃金娘']).toBeCloseTo(0.7)
    expect(calculate).toHaveBeenCalledTimes(2)
    expect(JSON.stringify(input)).toBe(before)
  })

  it('keeps one evaluation for an unassigned operator with zero rate at a threshold', () => {
    const calculate = vi.spyOn(morale, 'currentMoraleRates')
    expect(rates({ moods: { 芬: 12 }, rooms: {} }).rates['芬']).toBe(0)
    expect(calculate).toHaveBeenCalledTimes(1)
  })

  it('shares one immutable global context across dormitories within each call', () => {
    const originalPrepare = globalContext.buildRiicGlobalContext
    const prepare = vi
      .spyOn(globalContext, 'buildRiicGlobalContext')
      .mockImplementation((...args) => {
        const context = originalPrepare(...args)
        Object.freeze(context)
        Object.freeze(context.presentOperators)
        Object.freeze(context.effectivePowerStations)
        Object.freeze(context.silentResonance)
        return context
      })
    const input = {
      moods: Object.fromEntries(
        ['流明', '芬', '纯烬艾雅法拉', '香草', '蜜莓', '桑葚', '承曦格雷伊'].map((name) => [
          name,
          10
        ])
      ),
      rooms: {
        dormitory_1: { roster: ['流明', '芬'], level: 5 },
        dormitory_2: { roster: ['纯烬艾雅法拉', '香草'], level: 5 },
        meeting: { roster: ['蜜莓', '桑葚'], level: 3 },
        room_1_1: { roster: ['承曦格雷伊'], facility: 'power', level: 3 }
      }
    }
    const before = JSON.stringify(input)
    const result = rates(input)
    expect(result.rates['芬']).toBeCloseTo(-4.25)
    expect(result.rates['香草']).toBeCloseTo(-4.18)
    expect(prepare).toHaveBeenCalledTimes(1)
    expect(JSON.stringify(input)).toBe(before)
    input.rooms.room_1_1.roster = []
    expect(rates(input).rates['芬']).toBeCloseTo(-4.2)
    expect(prepare).toHaveBeenCalledTimes(2)
  })
})

function singleRoom(moods: Record<string, number>, recipient?: string) {
  return {
    moods,
    rooms: { dormitory_1: { roster: Object.keys(moods), level: 5, singleRecipient: recipient } }
  }
}

describe('one ordinary single-target bonus per dormitory', () => {
  const moods = { 安赛尔: 24, 琴柳: 24, 芬: 12, 香草: 4, 黑角: 24 }

  it('uses a confirmed provider without assigning a second bonus to the lowest-mood roommate', () => {
    const result = rates({ ...singleRoom(moods), singleTargets: { 安赛尔: '芬' } })
    expect(result.rates).toEqual({ 安赛尔: -4, 琴柳: -4, 芬: -4.55, 香草: -4, 黑角: -4 })
    expect(result.automaticTargets).toEqual({})
  })

  it('keeps the measured recipient and takes only the highest applicable bonus without a timer', () => {
    const input = singleRoom({ 蜜莓: 24, 芙蓉: 24, 森蚺: 15, 芬: 5 }, '森蚺')
    const result = rates(input)
    expect(result.rates).toEqual({ 蜜莓: -4, 芙蓉: -4, 森蚺: -4.7, 芬: -4 })
    expect(result.unquantified).toEqual([])
    expect(rates({ ...input, stages: { 蜜莓: [0, 1] } }).rates['森蚺']).toBeCloseTo(-4.55)
  })

  it('uses a countdown without assigning the bonus to an untimed roommate', () => {
    const input = singleRoom(moods, '芬')
    const room = { ...input.rooms.dormitory_1, recoveryTimers: { 芬: { rate: 3.5 } } }
    const result = rates({ moods, rooms: { dormitory_1: room } })
    expect(result.rates).toEqual({ 安赛尔: -4, 琴柳: -4, 芬: -3.5, 香草: -4, 黑角: -4 })
    expect(result.unquantified).toEqual([])
    expect(result.automaticTargets).toEqual({})
  })

  it('keeps a measured recipient independent of both an old target and source strength', () => {
    const room = singleRoom(moods, '芬')
    const predicted = rates(singleRoom(moods)).automaticTargets
    const input = { ...room, singleTargets: { 琴柳: '香草' }, automaticTargets: predicted }
    const result = rates(input)
    expect(result.rates).toEqual({ 安赛尔: -4, 琴柳: -4, 芬: -4.7, 香草: -4, 黑角: -4 })
    expect(result.automaticTargets).toEqual({})
    expect(rates({ ...input, moods: { 安赛尔: 24, 琴柳: 24, 香草: 4 } }).rates['香草']).toBe(-4)
  })

  it('applies only the highest bonus to one automatic recipient regardless of bed order', () => {
    const input = singleRoom(moods)
    const correct = { 安赛尔: -4, 琴柳: -4, 芬: -4, 香草: -4.7, 黑角: -4 }
    const first = rates(input)
    expect(first.rates).toEqual(correct)
    input.rooms.dormitory_1.roster.reverse()
    expect(rates(input).rates).toEqual(correct)
    const cached = { ...singleRoom(moods), automaticTargets: first.automaticTargets }
    expect(rates({ ...cached, moods: { 安赛尔: 24, 琴柳: 24, 芬: 12 } }).rates['芬']).toBe(-4)
    expect(rates({ ...cached, moods: { ...moods, 香草: 24 } }).rates['芬']).toBeCloseTo(-4.7)
  })

  it('evaluates each room independently at the same instant', () => {
    const first = singleRoom(moods, '芬')
    const result = rates({
      moods: { ...moods, 芙蓉: 24, 翎羽: 7 },
      rooms: { ...first.rooms, dormitory_2: { roster: ['芙蓉', '翎羽'], level: 5 } }
    })
    expect(result.rates['芬']).toBeCloseTo(-4.7)
    expect(result.rates['香草']).toBe(-4)
    expect(result.rates['翎羽']).toBeCloseTo(-4.55)
  })

  it.each([
    ['蓝毒', '芬', -5],
    ['芬', '蓝毒', -4.55]
  ])('compares the actual directed bonus for %s', (recipient, other, expected) => {
    const input = singleRoom({ 深靛: 24, 安赛尔: 24, 蓝毒: 16, 芬: 12 }, String(recipient))
    const result = rates(input)
    expect(result.rates[String(recipient)]).toBe(expected)
    expect(result.rates[String(other)]).toBe(-4)
    expect(result.automaticTargets).toEqual({})
  })

  it('uses unlocked stages and keeps the group bonus from the same provider', () => {
    const input = singleRoom({ 波登可: 24, 安赛尔: 24, 芬: 12, 香草: 4 }, '芬')
    const base = rates({ ...input, stages: { 波登可: [0, 1] } })
    expect(base.rates['芬']).toBeCloseTo(-4.55)
    expect(base.rates['香草']).toBe(-4)
    const promoted = rates({ ...input, stages: { 波登可: [1, 1] } })
    expect(promoted.rates['芬']).toBeCloseTo(-4.8)
    expect(promoted.rates['香草']).toBeCloseTo(-4.15)
    expect(
      rates({ ...input, stages: { 波登可: [1, 1] }, singleTargets: { 安赛尔: '芬' } }).rates['芬']
    ).toBeCloseTo(-4.7)
  })

  it('preserves self recovery and the fixed charger rate when the other source is confirmed', () => {
    const input = singleRoom({ 古米: 11, 安赛尔: 24, 芬: 12, 香草: 4, 菲亚梅塔: 1 }, '芬')
    const result = rates({ ...input, singleTargets: { 安赛尔: '芬' } })
    expect(result.rates).toEqual({ 古米: -4.35, 安赛尔: -4, 芬: -4.55, 香草: -4, 菲亚梅塔: -2 })
  })

  it('allows an observed skill-bearing recipient with other unfinished residents', () => {
    const input = singleRoom({ 断罪者: 15, 安赛尔: 12, 芬: 7, 菲亚梅塔: 1 }, '断罪者')
    expect(rates(input).rates).toEqual({ 断罪者: -4.55, 安赛尔: -4, 芬: -4, 菲亚梅塔: -2 })
  })

  it('keeps the equal share and compares effective rates for a sole unfinished resident', () => {
    const input = singleRoom({ 冰酿: 24, 安赛尔: 24, 琴柳: 24, 芬: 10, 香草: 24 }, '芬')
    expect(rates(input).rates['芬']).toBeCloseTo(-4.8)
    input.moods['香草'] = 10
    expect(rates(input).rates['芬']).toBeCloseTo(-5.1)
    expect(rates(input).rates['香草']).toBeCloseTo(-4.4)
    expect(
      rates({ ...input, moods: { 冰酿: 24, 安赛尔: 24, 琴柳: 24, 香草: 10 } }).rates['香草']
    ).toBeCloseTo(-4.4)
  })

  it('does not give an unidentified timed bonus to a second resident', () => {
    const moods = { 安赛尔: 24, 芬: 12, 香草: 4 }
    const room = { roster: Object.keys(moods), level: 5, recoveryTimers: { 芬: { rate: 4.55 } } }
    const forecast = (singleRecipient?: string) =>
      rates({
        moods,
        rooms: { dormitory_1: { ...room, singleRecipient } }
      })
    expect(forecast().rates['芬']).toBeCloseTo(-4.55)
    expect(forecast().rates['香草']).toBe(-4)
    expect(forecast('芬').rates['香草']).toBe(-4)
    expect(forecast('香草').rates['香草']).toBeCloseTo(-4.55)
  })

  it('retains the transferred bonus across later mood crossings', () => {
    const baseline = { 琴柳: 24, 芬: 23, 香草: 10, 黑角: 11 }
    const room = {
      roster: Object.keys(baseline),
      level: 5,
      singleRecipient: '芬',
      recoveryTimers: { 香草: { rate: 4, baseline }, 黑角: { rate: 4, baseline } }
    }
    const rooms = { dormitory_1: room }
    const first = rates({ moods: { ...baseline, 芬: 24 }, rooms })
    expect(first.rates['香草']).toBeCloseTo(-4.7)
    const next = rates({
      moods: { 琴柳: 24, 芬: 24, 香草: 19, 黑角: 18 },
      rooms,
      automaticTargets: first.automaticTargets
    })
    expect(next.rates['香草']).toBeCloseTo(-4.7)
    expect(next.rates['黑角']).toBe(-4)
  })

  it('keeps the same projected recipient when two measured moods change order before either is full', () => {
    const baseline = { 刺玫: 24, 闪灵: 24, 断罪者: 24, 芬: 15, 香草: 15.1 }
    const room = {
      roster: Object.keys(baseline),
      level: 5,
      recoveryTimers: { 芬: { rate: 5, baseline }, 香草: { rate: 4.25, baseline } }
    }
    const result = rates({
      moods: { ...baseline, 芬: 18, 香草: 17.65 },
      rooms: { dormitory_1: room }
    })
    expect(result.rates['芬']).toBeCloseTo(-4.9)
    expect(result.rates['香草']).toBeCloseTo(-4.25)
  })

  it('transfers at most one ordinary bonus when only the providers still need recovery', () => {
    const baseline = { 刺玫: 24, 闪灵: 10, 断罪者: 12, 芬: 22 }
    const room = {
      roster: Object.keys(baseline),
      level: 5,
      singleRecipient: '芬',
      recoveryTimers: { 闪灵: { rate: 4.25, baseline }, 断罪者: { rate: 4.25, baseline } }
    }
    const result = rates({ moods: { ...baseline, 芬: 24 }, rooms: { dormitory_1: room } })
    expect(result.rates['闪灵']).toBeCloseTo(-4.95)
    expect(result.rates['断罪者']).toBeCloseTo(-4.25)
  })

  it('replaces the single bonus with the full shared bonus without stacking either provider', () => {
    const baseline = { 冰酿: 24, 闪灵: 24, 断罪者: 24, 芬: 10, 香草: 19 }
    const room = {
      roster: Object.keys(baseline),
      level: 5,
      singleRecipient: '芬',
      recoveryTimers: { 芬: { rate: 5.15, baseline }, 香草: { rate: 4.4, baseline } }
    }
    const forecast = (name: string) =>
      rates({ moods: { ...baseline, [name]: 24 }, rooms: { dormitory_1: room } })
    expect(forecast('香草').rates['芬']).toBeCloseTo(-4.8)
    expect(forecast('芬').rates['香草']).toBeCloseTo(-4.8)
  })

  it('counts a pending charge only for the shared pool and leaves Fiammetta at her fixed rate', () => {
    const baseline = { 冰酿: 24, 菲亚梅塔: 20, 芬: 10, 波卜: 24, 闪灵: 24 }
    const room = {
      roster: Object.keys(baseline),
      level: 5,
      singleRecipient: '芬',
      recoveryTimers: { 芬: { rate: 5, baseline } }
    }
    const forecast = (pendingCharge: boolean) =>
      rates({
        moods: { ...baseline, 菲亚梅塔: 24 },
        rooms: { dormitory_1: { ...room, pendingCharge } }
      })
    expect(forecast(true).rates['菲亚梅塔']).toBe(-2)
    expect(forecast(true).rates['芬']).toBe(-5)
    // The remaining resident gets 0.21 from 波卜 and 0.8 from Coldshot, replacing 0.4 and 0.75.
    expect(forecast(false).rates['芬']).toBeCloseTo(-4.86)
    expect(forecast(true).rates['波卜']).toBeCloseTo(-4.21)
  })

  it('applies only the highest fatigue bonus when both thresholds are present', () => {
    const baseline = { 刺玫: 24, 撷英调香师: 24, 芬: 12 }
    const room = {
      roster: Object.keys(baseline),
      level: 5,
      recoveryTimers: { 芬: { rate: 4, baseline } }
    }
    const rate = (mood: number) =>
      rates({ moods: { ...baseline, 芬: mood }, rooms: { dormitory_1: room } }).rates['芬']
    expect(rate(18)).toBe(-4)
    expect(rate(20)).toBeCloseTo(-3.9)
    expect(rate(23)).toBeCloseTo(-3.9)
  })

  it('merges conflicting cached predictions and retains the result only while positions are valid', () => {
    const input = singleRoom({ 安赛尔: 24, 芙蓉: 24, 芬: 12, 香草: 5 })
    const id = (name: string) => OPERATORS.find((operator) => operator.name === name)!.charId
    const room = 'dormitory_1'
    const previous = {
      [id('安赛尔')]: {
        room,
        target: id('芬'),
        providerPosition: `${room}:0:0`,
        targetPosition: `${room}:2:0`
      },
      [id('芙蓉')]: {
        room,
        target: id('香草'),
        providerPosition: `${room}:1:0`,
        targetPosition: `${room}:3:0`
      }
    }
    const result = rates({ ...input, automaticTargets: previous })
    expect(result.rates['芬']).toBe(-4)
    expect(result.rates['香草']).toBeCloseTo(-4.55)
    expect(Object.values(result.automaticTargets).map((entry) => entry.target)).toEqual([
      id('香草'),
      id('香草')
    ])
    const crossed = {
      ...input,
      moods: { ...input.moods, 芬: 3 },
      automaticTargets: result.automaticTargets
    }
    expect(rates(crossed).rates['香草']).toBeCloseTo(-4.55)
    expect(rates({ ...crossed, versions: { 香草: 1 } }).rates['芬']).toBeCloseTo(-4.55)
    expect(rates({ ...crossed, moods: { ...crossed.moods, 香草: 24 } }).rates['芬']).toBeCloseTo(
      -4.55
    )
  })
})
