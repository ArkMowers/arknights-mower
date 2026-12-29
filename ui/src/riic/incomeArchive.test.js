import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { reactive } from 'vue'
import { loadIncomeArchive, saveIncomeArchive } from './incomeArchive'

let stored, failWrite
beforeEach(() => {
  stored = undefined
  failWrite = false
  // Controlled IndexedDB boundary: commit only once all requests in a transaction finish.
  const db = {
    close: vi.fn(),
    transaction() {
      let active = 0
      let next = stored
      let aborted = false
      const tx = { error: null }
      const request = (action) => {
        active++
        const result = {}
        queueMicrotask(() => {
          if (aborted) return
          try {
            result.result = action()
            result.onsuccess?.()
          } catch (error) {
            aborted = true
            tx.error = error
            tx.onabort?.()
          }
          if (!--active && !aborted) {
            stored = next
            tx.oncomplete?.()
          }
        })
        return result
      }
      tx.objectStore = () => ({
        get: () => request(() => structuredClone(stored)),
        put: (value) =>
          request(() => {
            if (failWrite) throw new Error('quota')
            next = structuredClone(value)
          })
      })
      return tx
    }
  }
  vi.stubGlobal('indexedDB', {
    open() {
      const request = { result: db }
      queueMicrotask(() => request.onsuccess())
      return request
    }
  })
})
afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})
function record(savedAt = 1) {
  return {
    savedAt,
    result: {
      success: true,
      timelineData: { operatorTracks: [{ operatorName: '芬', workHours: 42 }] }
    },
    input: { plan: { conf: { rest: '芬' } }, settings: { sampleDays: 28 } },
    snapshot: {
      plan: { conf: { rest: '芬' } },
      image: new Blob(['original image']),
      theme: 'light'
    },
    progressLog: ['完成'],
    exportName: '排班'
  }
}
it('stores the image, inputs and result together and detaches later mutations', async () => {
  const data = record()
  const saving = saveIncomeArchive(data)
  data.input.settings.sampleDays = 1
  data.result.timelineData.operatorTracks[0].workHours = 100
  await saving
  const loaded = await loadIncomeArchive()
  expect(loaded.input.settings.sampleDays).toBe(28)
  expect(loaded.result.timelineData.operatorTracks[0].workHours).toBe(42)
  expect(await loaded.snapshot.image.text()).toBe('original image')
  expect(loaded.snapshot.plan).toEqual(loaded.input.plan)
})
it('retains the previous result if a replacement transaction fails', async () => {
  await saveIncomeArchive(record(1))
  failWrite = true
  await expect(saveIncomeArchive(record(2))).rejects.toThrow('quota')
  expect((await loadIncomeArchive()).savedAt).toBe(1)
})
it('saves shared report graphs and nested Vue state without JSON string expansion', async () => {
  const data = record()
  let shared = { roomId: 'room_1_1' }
  for (let i = 0; i < 30; i++) shared = { left: shared, right: shared }
  data.result.simulationReport = shared
  data.result.timelineData.report = shared
  data.input.settings = reactive({ sampleDays: 28, inventory: reactive({ gold: 42 }) })
  const stringify = vi.spyOn(JSON, 'stringify').mockImplementation(() => {
    throw new RangeError('Invalid string length')
  })
  const saving = saveIncomeArchive(data)
  data.input.settings.inventory.gold = 99
  await saving
  const loaded = await loadIncomeArchive()
  expect(stringify).not.toHaveBeenCalled()
  expect(loaded.result.simulationReport).toBe(loaded.result.timelineData.report)
  expect(loaded.result.simulationReport.left).toBe(loaded.result.simulationReport.right)
  expect(loaded.input.settings.inventory.gold).toBe(42)
  expect(await loaded.snapshot.image.text()).toBe('original image')
})
it('rejects a stale tab save while allowing renaming the current result', async () => {
  await saveIncomeArchive(record(2))
  await saveIncomeArchive({ ...record(1), exportName: '旧窗口' })
  expect((await loadIncomeArchive()).savedAt).toBe(2)
  await saveIncomeArchive({ ...record(2), exportName: '新名称' })
  expect((await loadIncomeArchive()).exportName).toBe('新名称')
})
it('returns no result for empty storage and reports incompatible data', async () => {
  expect(await loadIncomeArchive()).toBeNull()
  stored = { ...record(), version: 99 }
  await expect(loadIncomeArchive()).rejects.toThrow('格式不兼容')
})

it.each(['potential', 'settled'])(
  'recovers material costs from a saved %s report without changing prior income',
  async (outputMode) => {
    const data = record()
    data.result.summary = { orderLmd: 8000, totalScore82: 123, lmdConsumed: 1600 }
    data.result.simulationReport = {
      observedHours: 48,
      elapsedHours: 72,
      assumptions: { warmupHours: 24 },
      production: {
        assumptions: { outputMode },
        sample: { outflows: { lmd: 3200, orirock: 4, device: 2 } },
        events: [
          { type: 'manufacture-cost', time: 0, delta: { lmd: -1600, orirock: -2 } },
          { type: 'manufacture-cost', time: 24, delta: { lmd: -3200, orirock: -4, device: -2 } },
          { type: 'manufacture-cost', time: 73, delta: { device: -99 } }
        ]
      }
    }
    await saveIncomeArchive(data)
    const loaded = await loadIncomeArchive()
    expect(loaded.result.summary).toEqual({
      orderLmd: 8000,
      totalScore82: 123,
      lmdConsumed: 1600,
      orirockConsumed: 2,
      deviceConsumed: 1
    })
    expect(stored.result.summary).toEqual(data.result.summary)
  }
)

it('leaves unknown material costs absent when an old result has no production report', async () => {
  const data = record()
  data.result.summary = { orderLmd: 8000, lmdConsumed: 1600 }
  await saveIncomeArchive(data)
  expect((await loadIncomeArchive()).result.summary).toEqual(data.result.summary)
})

it('archives binary samples without expanding the session and restores the same editable rows', async () => {
  const { createIncomeSegmentRecorder, restoreIncomeSegments, pendingIncomePacket } =
    await import('./incomeSegments')
  const data = record()
  const recorder = createIncomeSegmentRecorder()
  const segment = {
    start: 24,
    end: 24 + 1e-7,
    occupants: { room_1_1_1: 'A' },
    bedOccupants: {},
    morale: { A: -0 },
    efficiencyPercent: { room_1_1: 100.005 }
  }
  recorder.record(segment)
  data.result.simulationReport = { segments: recorder.finish() }
  restoreIncomeSegments(data.result)
  const saving = saveIncomeArchive(reactive(data))
  expect(pendingIncomePacket(data.result.simulationReport, 'segments')).toBeTruthy()
  data.result.simulationReport.segments[0].morale.A = 99
  await saving
  expect(stored.result.simulationReport.segments.blocks[0].values).toBeInstanceOf(Blob)
  const loaded = await loadIncomeArchive()
  expect(pendingIncomePacket(loaded.result.simulationReport, 'segments')).toBeTruthy()
  await saveIncomeArchive(loaded)
  expect((await loadIncomeArchive()).result.simulationReport.segments).toStrictEqual([segment])
  stored.result.simulationReport.segments.blocks[0].values = new Blob([new Uint8Array(3)])
  await expect(loadIncomeArchive()).rejects.toThrow('分段')
})

it('keeps the chart and ledger compact through revaluation and archive restore', async () => {
  const { packIncomeResult, pendingIncomePacket, restoreIncomeResult, withIncomeSummary } =
    await import('./incomeTransfer')
  const { createIncomeSegmentRecorder } = await import('./incomeSegments')
  const data = record()
  const events = Array.from({ length: 512 }, (_, time) => ({
    time,
    type: 'manufacture-collected',
    delta: { gold: time + 1 }
  }))
  const entries = events.map(({ type, delta }, i) => ({
    reason: i + 1 + ':' + type,
    delta: { ...delta }
  }))
  const ledger = { entries, appliedReasons: entries.map((e) => e.reason) }
  const intervals = Array.from({ length: 2048 }, (_, start) => ({
    start,
    end: start + 1,
    status: start % 2 ? 'resting' : 'working',
    endMorale: start % 2 ? undefined : 0
  }))
  const timeline = { facilityTracks: [], operatorTracks: [{ intervals }] }
  const source = {
    success: true,
    timelineData: timeline,
    simulationReport: {
      segments: createIncomeSegmentRecorder().finish(),
      production: { events, ledger }
    }
  }
  const transfer = packIncomeResult(source)
  expect(transfer).toHaveLength(2)
  data.result = structuredClone(source, { transfer })
  restoreIncomeResult(data.result)
  data.result = withIncomeSummary(data.result, {
    lmdConsumed: 0,
    orirockConsumed: 0,
    deviceConsumed: 0
  })
  await saveIncomeArchive(reactive(data))
  const { result } = await loadIncomeArchive()
  const production = result.simulationReport.production
  expect(pendingIncomePacket(result, 'timelineData')).toBeTruthy()
  expect(pendingIncomePacket(production, 'events')).toBeTruthy()
  expect(result.timelineData).toStrictEqual(timeline)
  expect(production.ledger).toStrictEqual(ledger)
  expect(production.events).toStrictEqual(events)
  production.events[0].delta.gold = 9
  expect(production.ledger.entries[0].delta.gold).toBe(1)
})
