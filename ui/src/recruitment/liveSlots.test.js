import { describe, expect, it } from 'vitest'
import { comboKey } from './format'
import {
  canSubmitManualChoice,
  currentSlots,
  forecastOperators,
  liveState,
  nextNotice,
  previewTransition,
  rotateNextSlot,
  slotChoices
} from './liveSlots'

function row(source, manualItems = []) {
  return currentSlots({ slots: [{ slot: 1, ...source }] }, manualItems)[0]
}
describe('当前公招', () => {
  it('一小时手动招募要求新手与其余标签共同匹配二星干员', () => {
    const saved = [{ tags: ['治疗'], stars: 3 }]
    expect(canSubmitManualChoice(saved, ['新手', '狙击干员'], 60)).toBe(true)
    expect(canSubmitManualChoice(saved, ['新手', '治疗'], 60)).toBe(false)
    expect(canSubmitManualChoice(saved, ['治疗'], 60)).toBe(false)
    expect(canSubmitManualChoice(saved, ['新手'], 540)).toBe(false)
  })

  it('带回支援机械选法时保留 3 小时 50 分的名单，不影响其他组合', () => {
    const tags = ['特种干员', '输出', '近战位']
    const normal = slotChoices(tags, {})
    const carried = slotChoices(tags, {}, ['特种干员'], 230)
    const key = comboKey(['特种干员'])
    expect(normal.byTags.get(key).durationMinutes).toBe(540)
    expect(carried.byTags.get(key).durationMinutes).toBe(230)
    expect(carried.byTags.get(key).guaranteedStars).toBe(1)
    expect(carried.byTags.get(comboKey(['输出']))).toEqual(normal.byTags.get(comboKey(['输出'])))
  })
  it('同一组有多个稀有标签时优先提示高资，提交后不再提示', () => {
    const tags = ['资深干员', '近战位', '高级资深干员', '输出', '生存']
    const slot = row({ state: 'available', tags })
    const first = liveState(row({ state: 'available', tags: ['支援机械'] }), null, 100)
    const available = liveState(slot, null, 100)
    expect(available.rare).toBe('高级资深干员')
    expect(nextNotice([first, available]).tag).toBe('高级资深干员')
    const queued = liveState(slot, { hire: { tags: ['高级资深干员'], minutes: 540 } }, 100)
    expect(queued.rare).toBeUndefined()
    expect(nextNotice([first, queued]).tag).toBe('支援机械')
  })

  it('收取未确认时，旧的完成状态不再提供收取入口，重新读到状态后恢复', () => {
    const failure = { action: 'collect', error: '未能识别公招位状态', updated_at: 100 }
    for (const original of [
      { state: 'completed' },
      { state: 'recruiting', observed_finish_at: 90 }
    ]) {
      const slot = liveState(row({ ...original, observed_at: 10 }), null, 300, failure)
      expect(slot).toMatchObject({
        status: 'unknown',
        needsCheck: true,
        estimated: false,
        issue: failure.error
      })
      expect(nextNotice([slot])).toBeNull()
      expect(previewTransition(slot, 'collect')).toBeFalsy()
      expect(previewTransition(slot, 'check')).toEqual({ check: true })
    }
    const fresh = liveState(row({ state: 'completed', observed_at: 101 }), null, 102, failure)
    expect(fresh).toMatchObject({ status: 'completed', needsCheck: false, issue: '' })
    const running = liveState(
      row({ state: 'recruiting', observed_finish_at: 960, observed_at: 99 }),
      null,
      110,
      failure
    )
    expect(running).toMatchObject({ status: 'recruiting', issue: '', timing: { remaining: 850 } })
    const later = liveState(
      row({ state: 'recruiting', observed_finish_at: 960, observed_at: 99 }),
      null,
      965,
      failure
    )
    expect(later).toMatchObject({ status: 'completed', estimated: true, issue: '' })
  })

  it('未识别、计时不完整和预计完成时提示检查，检查期间不重复提交', () => {
    for (const source of [
      { state: 'unknown' },
      { state: 'available' },
      { state: 'completed', collected: true },
      { state: 'available', tags: ['治疗'] },
      { state: 'recruiting' },
      { state: 'recruiting', observed_finish_at: 60 },
      { state: 'recruiting', expected_finish_at: 5 }
    ]) {
      const base = row(source)
      const state = liveState(base, null, 10)
      expect(state.needsCheck).toBe(true)
      expect(state.canStart).toBe(false)
      expect(previewTransition(state, 'hire', { tags: ['治疗'] })).toBeNull()
      expect(previewTransition(state, 'refresh')).toBeNull()
      const check = previewTransition(state, 'check')
      expect(check).toEqual({ check: true })
      const queued = liveState(base, check, 10)
      expect(queued.needsCheck || queued.canStart || queued.canRush).toBe(false)
      expect(queued.canCheck).toBe(false)
      expect(previewTransition(queued, 'check')).toBe(check)
      expect(previewTransition(queued, 'collect')).toBe(check)
      expect(previewTransition(queued, 'undo')).toBeNull()
    }
  })

  it('记录完整的公招位也能主动检查，保留原来的招募操作', () => {
    for (const source of [
      { state: 'completed' },
      { state: 'locked' },
      { state: 'available', tags: ['输出', '生存', '近战位', '远程位', '治疗'] },
      { state: 'recruiting', started_at: 1, observed_finish_at: 60 }
    ]) {
      const state = liveState(row(source), null, 10)
      expect(state.needsCheck).toBe(false)
      expect(state.canCheck).toBe(true)
      expect(previewTransition(state, 'check')).toEqual({ check: true })
    }
  })
  it('待手选的标签可以重新检查，已有请求或正在执行时不覆盖任务', () => {
    const tags = ['高级资深干员', '资深干员', '近战位', '远程位', '治疗']
    const source = { state: 'available', tags }
    const entry = { slot: 1, status: 'awaiting_choice', tags }
    const waiting = row(source, [entry])
    expect(liveState(waiting, null, 10)).toMatchObject({ canCheck: true, canStart: true })
    const queued = row(source, [{ ...entry, status: 'queued' }])
    expect(liveState(queued, null, 10).canCheck).toBe(false)
    for (const preview of [{ hire: { tags } }, { refresh: true }, { running: true, check: true }]) {
      const state = liveState(row(source), preview, 10)
      expect(state.canCheck).toBe(false)
      expect(previewTransition(state, 'check')).toBe(preview)
    }
  })
  it('未解锁和未记录的公招位不接受许可，也不使用上次招募结果', () => {
    const slots = currentSlots(
      {
        slots: [
          { slot: 2, state: 'locked', tags: [{ tag: '医疗干员' }], last_result: { name: '芬' } }
        ]
      },
      [{ slot: 2, status: 'queued' }]
    )
    expect(slots.map((s) => s.status)).toEqual(['unknown', 'locked', 'unknown', 'unknown'])
    for (const slot of slots) {
      const state = liveState(slot, null, 10)
      expect(state.canStart || state.canRush).toBe(false)
      expect(previewTransition(state, 'collect')).toBeNull()
      expect(forecastOperators(state.selected)).toEqual([])
    }
  })
  it('已提交的标签优先于上轮记录，换组后清除预览', () => {
    const old = { state: 'completed', selected_tags: ['重装干员'], tags: [{ tag: '防护' }] }
    const pending = {
      slot: 1,
      id: 9,
      status: 'queued',
      tags: ['支援机械', '治疗'],
      selected_tags: ['支援机械'],
      duration_minutes: 230
    }
    const queued = row(old, [pending])
    expect(queued.selected).toEqual(['支援机械'])
    expect(queued.minutes).toBe(230)
    expect(queued.key).not.toEqual(row(old, [{ ...pending, id: 10 }]).key)
    const state = liveState(queued, null, 100)
    expect(state.canRush).toBe(true)
    expect(previewTransition(state, 'rush')).toEqual({ rush: true })
    expect(previewTransition(state, 'collect')).toBeNull()
    expect(nextNotice([state]).text).toContain('等待 Mower 执行')
  })
  it('模拟开始招募后能追加加急许可并依次撤回，保留原始记录', () => {
    const source = row({
      state: 'available',
      tags: ['治疗', '近战位', '远程位', '生存', '输出'].map((tag) => ({ tag }))
    })
    const choice = { tags: ['治疗'], minutes: 540 }
    const start = liveState(source, null, 10)
    const hire = previewTransition(start, 'hire', choice)
    const waiting = liveState(source, hire, 10)
    expect(waiting.selected).toEqual(choice.tags)
    expect(waiting.canStart).toBe(false)
    const rush = previewTransition(waiting, 'rush')
    expect(rush).toEqual({ hire: choice, rush: true })
    expect(previewTransition(liveState(source, rush, 10), 'undo')).toEqual(hire)
    expect(previewTransition(waiting, 'undo')).toBeNull()
    expect(source.selected).toBeNull()
    const real = liveState(
      row({}, [{ slot: 1, status: 'awaiting_choice', tags: ['治疗'] }]),
      null,
      10
    )
    expect(previewTransition(real, 'hire', choice)).toBeNull()
  })
  it('等待刷新时保留原始标签，不能再招募或加急，撤回后可以选择', () => {
    const tags = ['高级资深干员', '远程位', '术师干员', '群攻', '输出']
    const source = row({ state: 'available', tags: tags.map((tag) => ({ tag })) })
    const start = liveState(source, null, 10)
    const preview = previewTransition(start, 'refresh')
    const waiting = liveState(source, preview, 12)
    expect(preview).toEqual({ refresh: true })
    expect(waiting.tags).toEqual(tags)
    expect(waiting.canStart || waiting.canRush).toBe(false)
    expect(nextNotice([waiting]).text).toContain('等待 Mower 执行')
    expect(liveState(source, previewTransition(waiting, 'undo'), 13).canStart).toBe(true)
    expect(previewTransition(liveState(row({ state: 'locked' }), null, 13), 'refresh')).toBeNull()
  })
  it('倒计时结束后不允许加急，只有确认为招募完成时才能预览收取', () => {
    const source = row({ state: 'recruiting', expected_finish_at: 100 })
    expect(liveState(source, null, 99).canRush).toBe(true)
    const expired = liveState(source, null, 100)
    expect(expired.canRush).toBe(false)
    expect(expired.estimated).toBe(true)
    expect(previewTransition(expired, 'collect')).toEqual({ collect: true })
    const done = liveState(row({ state: 'completed' }), null, 100)
    expect(previewTransition(done, 'collect')).toEqual({ collect: true })
    expect(nextNotice([done]).text).toContain('招募完成')
    const rare = liveState(row({ state: 'available', tags: ['支援机械'] }), null, 100)
    expect(nextNotice([done, rare]).text).toContain('支援机械')
  })
})
describe('可能获得的干员', () => {
  it('缺开始记录时用已知时长或匹配本轮的预测时长显示进度，不套用九小时', () => {
    const timer = { state: 'recruiting', observed_finish_at: 8200 }
    const forecast = { selected_tags: ['支援机械'], duration_minutes: 230 }
    const source = { ...timer, forecast, link_status: 'recovered_unverified' }
    expect(liveState(row(source), null, 1300).timing.progress).toBe(50)
    expect(liveState(row({ ...timer, forecast }), null, 1300).timing.progress).toBeNull()
    expect(liveState(row({ ...timer, duration_minutes: 60 }), null, 6400).timing.progress).toBe(50)
    expect(
      liveState(row({ ...timer, duration_minutes: 60 }), null, 1300).timing.progress
    ).toBeNull()
    expect(liveState(row(source), null, 8199).timing.progress).toBeLessThan(100)
    expect(liveState(row(source), null, 8200).timing.progress).toBe(100)
  })
  it('跨次读到同一轮倒计时后保留预测，不把预测写入已选标签', () => {
    const source = {
      state: 'recruiting',
      link_status: 'recovered_unverified',
      selected_tags: null,
      observed_finish_at: 33400,
      forecast: { selected_tags: [], duration_minutes: 540 }
    }
    const slot = liveState(row(source), null, 2507)
    expect(slot.selected).toBeNull()
    expect(forecastOperators(slot.forecastTags, slot.forecastMinutes).length).toBeGreaterThan(8)
    expect(liveState(row({ ...source, state: 'available' }), null, 2507).forecastTags).toBeNull()
  })

  it('悬停一个位置时其他位置仍可轮播，移开后按号位继续', () => {
    const first = { slot: 1, interacting: true, rotate: () => true }
    const second = { slot: 2, interacting: false, rotate: () => true }
    expect(rotateNextSlot([second, first], 0)).toBe(2)
    first.interacting = false
    expect(rotateNextSlot([second, first], 2)).toBe(1)
  })

  it('区分未记录标签、未选标签和短时招募，按星级和近期记录排序', () => {
    expect(forecastOperators(null, 540)).toEqual([])
    const pool = forecastOperators([], 540)
    expect(pool.length).toBeGreaterThan(8)
    expect(pool.every((op) => op.stars >= 3 && op.stars <= 5)).toBe(true)
    expect(forecastOperators([], 450)[0].stars).toBe(2)
    expect(forecastOperators(['支援机械'], 230)[0].stars).toBe(1)
    const event = { kind: 'result_observed', payload: { char_id: 'char_240_wyvern' } }
    const list = forecastOperators(
      ['先锋干员', '费用回复'],
      540,
      { char_240_wyvern: { owned: true, potential: 4 } },
      [event]
    )
    expect(list[0]).toMatchObject({ name: '香草', potential: 4, stars: 3 })
  })
  it('快选头像只显示保底星级，完整名单保留其他星级和潜能', () => {
    const { groups } = slotChoices(['先锋干员', '近战位', '治疗', '医疗干员', '远程位'], {
      char_123_fang: { owned: true, potential: 6 }
    })
    expect(groups.some((g) => g.candidates.some((op) => op.stars > g.guaranteedStars))).toBe(true)
    for (const g of groups) {
      expect(g.faces.length).toBeGreaterThan(0)
      expect(g.faces.length).toBeLessThanOrEqual(3)
      expect(g.faces.every((op) => op.stars === g.guaranteedStars)).toBe(true)
    }
    expect(groups.flatMap((g) => g.candidates).find((op) => op.name === '芬').potential).toBe(6)
  })
  it('按标签集合查找组合，保留当前潜能，未知潜能不推测', () => {
    const options = slotChoices(['高级资深干员', '输出', '近战位', '生存'], {
      char_172_svrash: { owned: true, potential: 3 },
      char_103_angel: { owned: false }
    })
    const key = comboKey(['输出', '高级资深干员'])
    const group = options.groups.find((g) => g.keys.includes(key))
    expect(group.candidates).toEqual(options.byTags.get(key).candidates)
    expect(group.candidates.find((op) => op.name === '银灰')?.potential).toBe(3)
    expect(group.candidates.find((op) => op.name === '能天使')?.unowned).toBe(true)
    expect(group.candidates.find((op) => op.name === '煌')?.potential).toBeNull()
    expect(options.groups.every((g) => g.tags.includes('高级资深干员'))).toBe(true)
  })
})
