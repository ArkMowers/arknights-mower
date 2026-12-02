import { describe, expect, it } from 'vitest'
import { navigationOrderOf, orderNavigation, sameNavigationOrder } from './navigationOrder'

const groups = [
  { id: 'base', title: '基建运转' },
  { id: 'daily', title: '每日事项' },
  { id: 'periodic', title: '定期任务' }
]
const entries = [
  { id: 'runorder', group: 'base' },
  { id: 'clue', group: 'base' },
  { id: 'mail', group: 'daily' },
  { id: 'stage-plan', group: 'periodic' },
  { id: 'recruit', group: 'periodic' }
]
const ids = (ordered) => ordered.map((group) => [group.id, group.items.map((item) => item.id)])

describe('右侧导航的自定义顺序', () => {
  it('没有保存的顺序时按默认顺序排列', () => {
    expect(ids(orderNavigation(groups, entries))).toEqual([
      ['base', ['runorder', 'clue']],
      ['daily', ['mail']],
      ['periodic', ['stage-plan', 'recruit']]
    ])
  })

  it('分组整体换位，条目只在自己的分组内换位', () => {
    const order = { groups: ['periodic', 'base'], entries: ['recruit', 'clue', 'mail'] }
    expect(ids(orderNavigation(groups, entries, order))).toEqual([
      ['periodic', ['recruit', 'stage-plan']],
      ['base', ['clue', 'runorder']],
      ['daily', ['mail']]
    ])
  })

  it('新加入的条目排在已保存的条目后面，已不存在的标识被忽略', () => {
    const order = { groups: ['removed', 'periodic'], entries: ['removed', 'recruit'] }
    const ordered = orderNavigation(groups, [...entries, { id: 'new', group: 'periodic' }], order)
    expect(ids(ordered)[0]).toEqual(['periodic', ['recruit', 'stage-plan', 'new']])
    expect(ids(ordered).map(([id]) => id)).toEqual(['periodic', 'base', 'daily'])
  })

  it('保存的内容与排列一一对应', () => {
    const ordered = orderNavigation(groups, entries, { groups: ['daily'] })
    const order = navigationOrderOf(ordered)
    expect(order).toEqual({
      groups: ['daily', 'base', 'periodic'],
      entries: ['mail', 'runorder', 'clue', 'stage-plan', 'recruit']
    })
    expect(sameNavigationOrder(orderNavigation(groups, entries, order), ordered)).toBe(true)
    expect(sameNavigationOrder(orderNavigation(groups, entries), ordered)).toBe(false)
  })
})
