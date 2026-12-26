import { describe, expect, it } from 'vitest'
import { createLogRowPresenter } from './logPresentation'
import { normalizeLogSource } from './logSource'
import { analyzeLogTimeline, buildLogTimeline } from './logTimeline'

function renderTimeline(records) {
  const lines = records.map(normalizeLogSource)
  const facilityPlan = {}
  const { present, presentLines } = createLogRowPresenter([], facilityPlan)
  return buildLogTimeline(analyzeLogTimeline(lines), {
    rows: presentLines(lines),
    present,
    facilityPlan,
    running: true,
    detailsVisible: () => false,
    waitDurations: new Map(),
    interruptedLifecycleKeys: new Set(),
    interruptedRecruitmentIds: new Set(),
    animatedLineKeys: new Set()
  })
}

describe('running log timeline', () => {
  it('keeps slow, interrupted and unrelated mood batches separate from short runs', () => {
    const batch = (id, at, { label = '基建调度', phase = 'completed', ms = 1 } = {}) =>
      ['started', phase].map((state, index) => ({
        id: `${id}-${state}`,
        at: at + index * ms,
        text: `20:35:08 INFO ${state}`,
        event: {
          type: 'mood-calculation',
          id,
          label,
          phase: state,
          anchor: !index,
          summary: state
        }
      }))
    const summaries = (lines) =>
      renderTimeline(lines)
        .items.filter((item) => item.calculation)
        .map((item) => item.calculation.summary)
    const first = batch('a', 100)
    const second = batch('b', 200)
    expect(summaries([...first, ...second])).toEqual(['基建调度：完成 2 次心情推算'])
    const withDetail = (level) => [
      ...first,
      second[0],
      {
        id: 'stat',
        at: 200,
        parent: { type: 'mood-calculation', id: 'b' },
        text: `20:35:08 ${level} 心情推算统计：计时调用 2 次，调用技能引擎 1 次`
      },
      second[1]
    ]
    expect(summaries(withDetail('INFO'))).toEqual(['基建调度：完成 2 次心情推算'])
    expect(summaries(withDetail('DEBUG'))).toEqual(['completed', 'completed'])
    for (const other of [
      batch('b', 5200),
      batch('b', 10),
      batch('b', 200, { label: '换班规划' }),
      batch('b', 200, { ms: 500 }),
      batch('b', 200, { phase: 'failed' })
    ]) {
      expect(summaries([...first, ...other])).toHaveLength(2)
    }
    const warning = { id: 'warning', text: '20:35:08 WARNING 读数不确定' }
    expect(summaries([...first, warning, ...second])).toHaveLength(2)
    expect(summaries([...first, second[0], warning, second[1]])).toHaveLength(2)
    expect(summaries([first[1], ...second])).toEqual(['completed'])
  })

  it('updates the original facility heading and shows an ordinary row if the anchor is evicted', () => {
    const arrangement = {
      type: 'facility-arrangement',
      id: 'meeting-entry',
      phase: 'started',
      anchor: true,
      room: 'meeting',
      label: '会客室',
      agents: ['阿米娅']
    }
    const start = { id: 1, text: '17:47:22 INFO 会客室', event: arrangement }
    const end = {
      id: 3,
      text: '17:48:07 INFO 已安排阿米娅进驻会客室',
      event: { ...arrangement, phase: 'completed', anchor: false }
    }
    const completed = renderTimeline([start, { id: 2, text: 'INFO 中间记录' }, end])
    expect(completed.items.find((item) => item.arrangement)).toMatchObject({
      key: 'id:1',
      headingStamp: { time: '17:47:22' },
      arrangement: { phase: 'completed', inProgress: false }
    })
    expect(completed.items.find((item) => item.key === 'id:3').sourceOnly).toBe(true)

    const retained = renderTimeline([end])
    expect(retained.blocks[0].items[0]).toMatchObject({
      key: 'id:3',
      row: { text: end.text }
    })
    expect(retained.items[0].sourceOnly).toBeUndefined()
    expect(retained.items[0].arrangement).toBeUndefined()
  })

  it('keeps source order for a folded rescue task and includes only explicitly associated records', () => {
    const parent = { type: 'rescue-staffing', id: 'rescue-meeting' }
    const start = {
      id: 1,
      text: 'INFO 已生成救急换班任务',
      event: {
        ...parent,
        phase: 'queued',
        anchor: true,
        rooms: [{ room: 'meeting', label: '会客室', agents: ['阿米娅'], status: 'pending' }]
      }
    }
    const unrelated = { id: 2, text: 'INFO 会客室独立记录', room: 'meeting' }
    const warning = { id: 3, text: 'WARNING 救急换班明细', parent }
    const { blocks } = renderTimeline([start, unrelated, warning])
    const rescue = blocks.find((block) => block.parent)
    expect(rescue.sources).toEqual([
      { key: 'id:1', index: 0, text: start.text },
      { key: 'id:3', index: 2, text: warning.text }
    ])
    expect(rescue.items).toEqual([
      expect.objectContaining({ key: 'rescue-display:id:3', sourceKey: 'id:3' })
    ])
    expect(blocks.find((block) => block.key === 'id:2').items[0].row.text).toBe(unrelated.text)
  })
})
