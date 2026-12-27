import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { effectScope, isReactive, reactive, ref, watch } from 'vue'
import axios from 'axios'
import { useRecordStore } from '@/stores/record'
import { useMoodGroups } from './useMoodGroups'

vi.mock('axios', () => ({ default: { get: vi.fn() } }))

describe('mood chart snapshots', () => {
  let scope
  let board
  let report

  beforeEach(() => {
    setActivePinia(createPinia())
    scope = effectScope()
    board = reactive({
      groupOrder: [],
      hiddenGroups: [],
      views: [{ id: 'mine', name: '自选', operators: ['夕', '令'] }]
    })
    report = ref([])
  })

  afterEach(() => {
    scope.stop()
    vi.resetAllMocks()
  })

  async function load(data) {
    const moodData = { labels: data.map((p) => p.x), datasets: [{ label: '夕', data }] }
    axios.get.mockResolvedValueOnce({ data: [{ groupName: '默认', moodData }] })
    report.value = await useRecordStore().getMoodRatios({ includeWorkRest: false })
  }

  it('skips samples during deep chart watches but publishes replacements and reorders', async () => {
    const read = vi.fn(() => 16)
    await load([
      {
        x: 1,
        get y() {
          return read()
        }
      }
    ])
    const { groups } = scope.run(() => useMoodGroups(board, report, async () => []))
    const changed = vi.fn()
    // vue-chartjs watches the data prop deeply, including the time axis.
    scope.run(() => watch(groups, changed, { deep: true, flush: 'sync' }))
    const original = groups.value[1].moodData
    expect(isReactive(original.labels)).toBe(false)
    expect(isReactive(original.datasets[0].data)).toBe(false)
    expect(groups.value[0].moodData.datasets[0].data).not.toBe(original.datasets[0].data)
    board.groupOrder = ['默认', 'custom:mine']
    expect(groups.value.map((g) => g.boardKey)).toEqual(['默认', 'custom:mine'])
    expect(read).not.toHaveBeenCalled()
    expect(original.datasets[0].data[0].y).toBe(16)

    const replacement = [{ x: 2, y: 0, moodEvent: 'exhausted' }]
    changed.mockClear()
    await load(replacement)
    expect(changed).toHaveBeenCalled()
    expect(groups.value.map((g) => g.moodData.datasets[0].data)).toEqual([replacement, replacement])
  })

  it('keeps custom history intact and returns to current defaults when a refresh fails', async () => {
    await load([{ x: 1, y: 12 }])
    const history = Array.from({ length: 600 }, (_, x) => ({ x, y: x % 25 }))
    history[599] = { x: 599, y: 7, relatedOperator: '夕', moodEvent: 'fiammetta_charge' }
    const fetchSeries = vi.fn().mockResolvedValue([{ name: '令', data: history }])
    const { groups, refreshSeries, historyLimited } = scope.run(() =>
      useMoodGroups(board, report, fetchSeries)
    )
    await refreshSeries()
    const datasets = groups.value[0].moodData.datasets
    expect(datasets.map((d) => d.label)).toEqual(['夕', '令'])
    expect(datasets[1].data).toEqual(history)
    expect(isReactive(datasets[1].data[0])).toBe(false)
    fetchSeries.mockRejectedValueOnce(new Error('offline'))
    await refreshSeries()
    expect(historyLimited.value).toBe(true)
    expect(groups.value[0].missing).toEqual(['令'])
    expect(groups.value[0].moodData.datasets).toEqual([{ label: '夕', data: [{ x: 1, y: 12 }] }])
  })
})
