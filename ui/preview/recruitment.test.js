import axios from 'axios'
import { describe, expect, it } from 'vitest'
import { createPreviewAdapter, createPreviewData } from './mock.js'
import { recruitmentDay, dayEvidence, dayHireQuery, dayHires } from '../src/recruitment/activity'
import {
  createRecruitmentPreview,
  createRecruitmentStatisticsPreview,
  previewRecruitmentOptions,
  recruitmentEventArchive
} from './recruitment.js'

describe('公招离线预览', () => {
  it('提供四个公招位的示例状态，预计完成不会改变观察状态', () => {
    const preview = createRecruitmentPreview(1793102400)
    expect(preview.slots.map(({ slot, state }) => [slot, state])).toEqual([
      [1, 'recruiting'],
      [2, 'completed'],
      [3, 'available'],
      [4, 'locked']
    ])
    expect(preview.slots[0].expected_finish_at).toBeGreaterThan(preview.generated_at)
    expect(preview.slots[1].expected_finish_at).toBeNull()
    expect(preview.slots[2].tags.map(({ tag }) => tag)).toContain('高级资深干员')
    expect(preview.slots[3].tags).toBeNull()
    const ids = preview.recent_events.map(({ id }) => id)
    expect(ids).toEqual([...ids].sort((a, b) => b - a))
    expect(new Set(ids).size).toBe(ids.length)
    expect(
      preview.recent_events.every(({ occurred_at }) => occurred_at <= preview.generated_at)
    ).toBe(true)
  })

  it('通过现有预览适配器读取隔离的副本，不修改配置', async () => {
    const data = createPreviewData({ theme: 'light' })
    const client = axios.create({ adapter: createPreviewAdapter(data) })
    const response = await client.get('/recruitment/overview')
    expect(response.data.slots).toHaveLength(4)
    response.data.slots[0].tags[0].tag = '已修改副本'
    const reread = await client.get('/recruitment/overview')
    expect(reread.data.slots[0].tags[0].tag).toBe('先锋干员')
    expect(data.config).toEqual({ theme: 'light' })
    await expect(client.post('/recruitment/overview', {})).rejects.toBeTruthy()
  })

  it('示例中的出现记录可以按统计快照逐页读完', async () => {
    const client = axios.create({
      adapter: createPreviewAdapter(createPreviewData({ theme: 'light' }))
    })
    const { data: stats } = await client.get('/recruitment/statistics')
    const row = stats.tags.find((t) => t.tag === '近战位')
    const records = []
    for (let offset = 0; offset < row.count; offset += 20) {
      const { data } = await client.get('/recruitment/tag-groups', {
        params: { tag: row.tag, through: stats.tag_history.through, offset }
      })
      expect(data.groups.length).toBeLessThanOrEqual(20)
      records.push(...data.groups)
    }
    expect(new Set(records.map((g) => g.tag_group_id)).size).toBe(row.count)
    expect(records.slice(0, 5)).toEqual(row.records)
  })

  it.each(['00:03:30', '11:30:33', '19:30:00', '23:58:01'])(
    '预览时间为 %s 时明细仍与北京时间日汇总一致',
    (clock) => {
      const now = Date.parse('2026-12-12T' + clock + '+08:00') / 1000
      for (const days of [7, 30, 90]) {
        const stats = createRecruitmentStatisticsPreview(
          { start: now - days * 86400, end: now },
          now
        )
        for (const day of stats.daily.days) {
          expect(Object.values(day.tag_counts).reduce((a, b) => a + b, 0)).toBe(5 * day.tag_groups)
          const evidence = dayEvidence(stats, day.date)
          expect(evidence.results.length).toBeLessThanOrEqual(day.results)
          if (days === 7) expect(evidence.results).toHaveLength(day.results)
          expect(
            evidence.groups.filter((item) => item.tags.includes('高级资深干员')).length
          ).toBeLessThanOrEqual(day.top)
        }
        for (const row of stats.tags) {
          expect(stats.daily.days.reduce((n, d) => n + (d.tag_counts[row.tag] || 0), 0)).toBe(
            row.count
          )
        }
        for (const item of stats.rewards.details) {
          expect(item.occurred_at).toBeGreaterThanOrEqual(stats.filters.start)
          expect(item.occurred_at).toBeLessThan(stats.filters.end)
          expect(recruitmentDay(item.occurred_at)).not.toBeNull()
        }
      }
    }
  )

  it('统计使用完整示例历史，并支持时间和公招位筛选', async () => {
    const client = axios.create({ adapter: createPreviewAdapter(createPreviewData({})) })
    const all = (await client.get('/recruitment/statistics')).data
    const overview = (await client.get('/recruitment/overview')).data
    expect(overview.recent_events).toHaveLength(50)
    expect(all.coverage.complete_tag_groups).toBeGreaterThan(50)
    expect(all.tags.find(({ tag }) => tag === '高级资深干员').rate).toBe(
      all.summary.top / all.coverage.complete_tag_groups
    )
    const now = Date.now() / 1000
    const week = (
      await client.get('/recruitment/statistics', {
        params: { start: now - 7 * 86400, end: now, slot: 1 }
      })
    ).data
    expect(week.summary.complete_tag_groups).toBeLessThan(all.summary.complete_tag_groups)
    expect(week.filters.slot).toBe(1)
    expect(week.slots[1].complete_tag_groups).toBe(0)
    expect(all.inventory.items.map(({ name, count }) => [name, count])).toEqual([
      ['高级凭证', 188],
      ['资质凭证', 16520],
      ['招聘许可', 39]
    ])
    expect(week.inventory.items.map(({ name, count }) => [name, count])).toEqual(
      all.inventory.items.map(({ name, count }) => [name, count])
    )
    expect(all.current_potential.available).toBe(true)
    expect(all.current_potential.robots.some((robot) => robot.potential === 6)).toBe(true)
    expect(all.current_potential.robots.some((robot) => robot.owned === false)).toBe(true)
    expect(week.current_potential.robots).toEqual(all.current_potential.robots)
    expect(all.guarantees.dependencies.length).toBeGreaterThan(0)
    expect(all.rewards.account_bound).toBe(true)
    expect(all.rewards.coverage.results).toBeGreaterThan(0)
    expect(all.rewards.coverage.exact_certificate_results).toBeGreaterThan(0)
    expect(all.rewards.potential.observed_increase).toBeGreaterThan(0)
    expect(all.unavailable).toEqual([])
    expect(all.slot_usage.total.recruiting_seconds).toBeGreaterThan(0)
    expect(all.slot_usage.total.utilization_rate).toBe(
      all.slot_usage.total.recruiting_seconds / all.slot_usage.total.observed_seconds
    )
    expect(week.slot_usage.slots[1].observed_seconds).toBe(0)
    all.tags[0].count = -1
    expect((await client.get('/recruitment/statistics')).data.tags[0].count).toBeGreaterThanOrEqual(
      0
    )
    await expect(client.post('/recruitment/statistics', {})).rejects.toBeTruthy()
  })

  it('预览的账号绑定只修改示例状态，取消后不展示旧账号收益', async () => {
    const data = createPreviewData({})
    const client = axios.create({ adapter: createPreviewAdapter(data) })
    const before = (await client.get('/recruitment/account')).data
    expect(before.binding).toBeTruthy()
    await client.delete('/recruitment/account')
    const unbound = (await client.get('/recruitment/statistics')).data
    expect(unbound.rewards.account_bound).toBe(false)
    expect(unbound.office.latest).toBeNull()
    expect(unbound.office.recovered_count).toBeNull()
    await client.post('/recruitment/account', { account_key: before.accounts[0].account_key })
    const rebound = (await client.get('/recruitment/statistics')).data
    expect(rebound.rewards.account_bound).toBe(true)
    expect(rebound.office.latest.available).toBe(0)
    expect(rebound.office.latest.progress_percent).toBe(44)
    expect(data.config).toEqual({})
  })

  it('办公室示例保留截图读数，时间范围与公招位范围分别处理', () => {
    const now = 1800000000
    const all = createRecruitmentStatisticsPreview({}, now)
    const week = createRecruitmentStatisticsPreview({ start: now - 7 * 86400, end: now }, now)
    const slot = createRecruitmentStatisticsPreview(
      { start: now - 7 * 86400, end: now, slot: 2 },
      now
    )
    expect(all.office.latest.available).toBe(0)
    expect(all.office.latest.capacity).toBe(3)
    expect(all.office.latest.progress_percent).toBe(44)
    expect(all.office.latest.remaining_seconds).toBe(19063)
    expect(all.office.latest.next_refresh_at).toBe(now + 19063)
    expect(all.office.latest.observed_at).toBe(now)
    expect(all.office.spent_count).toBe(all.refresh.confirmed)
    expect(week.office.spent_count).toBe(week.refresh.confirmed)
    expect(week.office.recovered_count).toBeLessThan(all.office.recovered_count)
    expect(week.office.estimated_full_seconds).toBeLessThan(all.office.estimated_full_seconds)
    expect(week.office.latest).toEqual(all.office.latest)
    expect(slot.office).toEqual(week.office)
    const empty = createRecruitmentStatisticsPreview({}, now, { empty: true })
    expect(empty.office.latest).toBeNull()
    expect(empty.office.recovered_count).toBeNull()
  })
})

function previewClient(data = createPreviewData({})) {
  return axios.create({ adapter: createPreviewAdapter(data) })
}

describe('公招手动处理离线示例', () => {
  it('只返回待选择和等待执行的记录，组合与候选来自真实公招数据', async () => {
    const client = previewClient()
    const status = (await client.get('/recruitment/manual')).data
    expect(typeof status.generated_at).toBe('number')
    // 默认只返回等待选择的记录，避免与四席已完成状态冲突。
    expect(status.items).toHaveLength(1)
    expect(status.items.map((item) => item.status)).toEqual(['awaiting_choice'])
    const pending = status.items[0]
    expect(pending.slot).toBe(3)
    expect(pending.tags).toEqual(['高级资深干员', '资深干员', '近战位', '输出', '生存'])
    const combo = pending.combinations.find(
      (row) => [...row.tags].sort().join('|') === ['高级资深干员', '输出'].sort().join('|')
    )
    expect(combo.stars).toBe(6)
    const names = combo.candidates.map((candidate) => candidate.name)
    expect(names).toContain('能天使')
    expect(names).toContain('银灰')
    expect(combo.candidates.every((candidate) => candidate.stars === 6)).toBe(true)
    expect(pending.recommended.tags.length).toBeGreaterThan(0)
  })

  it('manual=queued 时额外演示等待执行状态', async () => {
    const client = previewClient(createPreviewData({}, { manualQueued: true }))
    const status = (await client.get('/recruitment/manual')).data
    expect(status.items.map((item) => item.status)).toEqual(['awaiting_choice', 'queued'])
    const queued = status.items[1]
    expect(queued.selected_tags).toEqual(['高级资深干员', '支援'])
    expect(queued.duration_minutes).toBe(540)
  })

  it('高级资深干员与资深干员同时选中时沿用后端的最高保底子集并保存全部所选标签', async () => {
    const client = previewClient()
    const tags = ['高级资深干员', '资深干员', '生存']
    const { data } = await client.post('/recruitment/manual', { id: 1, tags })
    expect(data.item.selected_tags).toEqual(tags)
    expect(data.item.expected_star).toBe(6)
    expect(data.item.duration_minutes).toBe(540)
  })

  it('选择后进入等待执行、可重复提交、可取消，校验非法组合', async () => {
    const data = createPreviewData({})
    const client = previewClient(data)
    const chosen = await client.post('/recruitment/manual', {
      id: 1,
      tags: ['高级资深干员', '输出']
    })
    expect(chosen.data.scheduled).toBe(true)
    expect(chosen.data.item.status).toBe('queued')
    expect(chosen.data.item.expected_star).toBe(6)
    expect(chosen.data.item.duration_minutes).toBe(540)
    expect(chosen.data.item.selected_tags).toEqual(['高级资深干员', '输出'])
    const updatedAt = chosen.data.item.updated_at
    const again = await client.post('/recruitment/manual', {
      id: 1,
      tags: ['输出', '高级资深干员']
    })
    expect(again.data.item.updated_at).toBe(updatedAt)
    await expect(client.post('/recruitment/manual', { id: 1, tags: ['治疗'] })).rejects.toBeTruthy()
    await expect(
      client.post('/recruitment/manual', { id: 99, tags: ['高级资深干员'] })
    ).rejects.toBeTruthy()
    const removed = await client.delete('/recruitment/manual/1')
    expect(removed.data.item.status).toBe('cancelled')
    const status = (await client.get('/recruitment/manual')).data
    expect(status.items).toEqual([])
    await expect(client.delete('/recruitment/manual/1')).rejects.toBeTruthy()
    await expect(client.delete('/recruitment/manual/not-a-number')).rejects.toBeTruthy()
  })
})

describe('公招记录事件分页离线示例', () => {
  it('按 after_id 递增分页，最近 50 条与总览一致', async () => {
    const client = previewClient()
    const overview = (await client.get('/recruitment/overview')).data
    const first = (await client.get('/recruitment/events', { params: { limit: 50, after_id: 0 } }))
      .data
    expect(first.events).toHaveLength(50)
    expect(first.has_more).toBe(true)
    const ids = first.events.map((event) => event.id)
    expect(ids).toEqual([...ids].sort((left, right) => left - right))
    expect(first.next_cursor).toBe(ids.at(-1))
    const second = (
      await client.get('/recruitment/events', {
        params: { limit: 50, after_id: first.next_cursor }
      })
    ).data
    expect(second.events[0].id).toBeGreaterThan(first.next_cursor)
    expect(second.next_cursor).toBe(second.events.at(-1).id)
    const archive = recruitmentEventArchive()
    const recent = archive.slice(-50).map((event) => event.id)
    expect(recent).toEqual(
      overview.recent_events.map((event) => event.id).sort((left, right) => left - right)
    )
  })

  it('原始聘用与所有日期、公招位的汇总一致，范围超出近期凭证明细时仍能查到干员', () => {
    for (const clock of ['02:00:00', '20:00:00']) {
      const now = Date.parse('2026-12-13T' + clock + '+08:00') / 1000
      const archive = recruitmentEventArchive(now)
      const rows = archive.filter((row) => row.kind === 'result_observed')
      const full = createRecruitmentStatisticsPreview({}, now)
      expect(rows).toHaveLength(full.summary.results)
      for (const slot of [null, 1, 2, 3, 4]) {
        const stats = createRecruitmentStatisticsPreview(
          { slot, start: now - 30 * 86400, end: now },
          now
        )
        for (const day of stats.daily.days) {
          const query = dayHireQuery(day.date, stats.filters)
          const details = dayEvidence(stats, day.date).results
          expect(dayHires([], rows, query)).toHaveLength(day.results)
          expect(dayHires(details, rows, query)).toHaveLength(day.results)
        }
      }
    }
  })

  it('支持公招位、类型和时间筛选，非法参数按后端规则拒绝', async () => {
    const client = previewClient()
    const bySlot = (await client.get('/recruitment/events', { params: { slot: 3, limit: 200 } }))
      .data
    expect(bySlot.events.length).toBeGreaterThan(0)
    expect(bySlot.events.every((event) => event.slot === 3)).toBe(true)
    const byKind = (
      await client.get('/recruitment/events', { params: { kind: 'decision', limit: 200 } })
    ).data
    expect(byKind.events.length).toBeGreaterThan(0)
    expect(byKind.events.every((event) => event.kind === 'decision')).toBe(true)
    const bounded = (
      await client.get('/recruitment/events', {
        params: { start: 0, end: Date.now() / 1000, limit: 10 }
      })
    ).data
    expect(bounded.events).toHaveLength(10)
    await expect(client.get('/recruitment/events', { params: { limit: 500 } })).rejects.toBeTruthy()
    await expect(
      client.get('/recruitment/events', { params: { kind: 'unknown' } })
    ).rejects.toBeTruthy()
    await expect(
      client.get('/recruitment/events', { params: { start: 200, end: 100 } })
    ).rejects.toBeTruthy()
  })

  it('before_id 反向翻页返回紧邻的更早一页，next_cursor 指向本页最早 id', async () => {
    const client = previewClient()
    const overview = (await client.get('/recruitment/overview')).data
    const newestIds = new Set(overview.recent_events.map((event) => event.id))
    const oldestId = Math.min(...newestIds)
    const page = (
      await client.get('/recruitment/events', {
        params: { before_id: oldestId, limit: 50 }
      })
    ).data
    const ids = page.events.map((event) => event.id)
    expect(ids).toEqual([...ids].sort((left, right) => left - right))
    expect(ids).toHaveLength(50)
    expect(ids.every((id) => id < oldestId && !newestIds.has(id))).toBe(true)
    expect(page.next_cursor).toBe(ids[0])
    expect(page.has_more).toBe(true)
    // after_id 与 before_id 不能同时使用，与后端参数校验一致。
    await expect(
      client.get('/recruitment/events', { params: { after_id: 0, before_id: oldestId } })
    ).rejects.toBeTruthy()
  })
})

describe('公招离线预览开关', () => {
  it('解析 manual 与 empty 查询开关', () => {
    expect(previewRecruitmentOptions('')).toEqual({
      manual: true,
      manualQueued: false,
      empty: false
    })
    expect(previewRecruitmentOptions('?view=records&manual=0')).toEqual({
      manual: false,
      manualQueued: false,
      empty: false
    })
    expect(previewRecruitmentOptions('?manual=queued')).toEqual({
      manual: true,
      manualQueued: true,
      empty: false
    })
    expect(previewRecruitmentOptions('?empty=1&manual=1')).toEqual({
      manual: true,
      manualQueued: false,
      empty: true
    })
  })

  it('manual=0 关闭待处理示例，其他数据保持完整', async () => {
    const client = previewClient(createPreviewData({}, { manual: false }))
    expect((await client.get('/recruitment/manual')).data.items).toEqual([])
    const overview = (await client.get('/recruitment/overview')).data
    expect(overview.recent_events).toHaveLength(50)
  })

  it('empty=1 返回空的四席、统计、手动处理与事件', async () => {
    const client = previewClient(createPreviewData({}, { empty: true }))
    const overview = (await client.get('/recruitment/overview')).data
    expect(overview.slots.map((slot) => slot.state)).toEqual([
      'unknown',
      'unknown',
      'unknown',
      'unknown'
    ])
    expect(overview.recent_events).toEqual([])
    const statistics = (await client.get('/recruitment/statistics')).data
    expect(statistics.summary.tag_groups).toBe(0)
    expect(statistics.tags).toEqual([])
    expect(statistics.coverage.complete_tag_groups).toBe(0)
    expect((await client.get('/recruitment/manual')).data.items).toEqual([])
    const events = (await client.get('/recruitment/events')).data
    expect(events.events).toEqual([])
    expect(events.has_more).toBe(false)
  })
})
