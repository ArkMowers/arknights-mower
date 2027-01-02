import { expect, it, vi } from 'vitest'
import { createIncomeSession } from './incomeSession'
import { createIncomeWorker } from './incomeWorkerFactory'
function setup() {
  const workers = [],
    state = {},
    update = vi.fn((patch) => Object.assign(state, patch))
  let now = 0
  const session = createIncomeSession({
    update,
    now: () => now,
    createWorker: () => {
      const worker = { postMessage: vi.fn(), terminate: vi.fn() }
      workers.push(worker)
      return worker
    }
  })
  return {
    workers,
    state,
    update,
    session,
    time: (value) => {
      now = value
    }
  }
}
it('freezes an automatic random seed only when expectation mode is disabled', () => {
  const { session, state, workers } = setup()
  let generated = 100
  const random = vi.spyOn(crypto, 'getRandomValues').mockImplementation((array) => {
    array[0] = ++generated
    return array
  })
  const settings = { expectationMode: false }
  session.start({}, settings)
  const seed = state.input.settings.seed
  expect(Number.isSafeInteger(seed)).toBe(true)
  expect(seed).toBeGreaterThanOrEqual(0)
  expect(seed).toBeLessThanOrEqual(0xffffffff)
  expect(workers[0].postMessage.mock.calls[0][0].settings.seed).toBe(seed)
  expect(settings).not.toHaveProperty('seed')
  session.cancel()
  session.start({}, settings)
  expect(state.input.settings.seed).toBe(102)
  expect(workers[0].postMessage.mock.calls[0][0].settings.seed).toBe(101)
  session.cancel()
  session.start({}, { expectationMode: true })
  expect(state.input.settings).toEqual({ expectationMode: true })
  expect(random).toHaveBeenCalledTimes(2)
  random.mockRestore()
})
it('cancels, retains observations and ignores late messages across runs', () => {
  const { workers, state, session, time } = setup(),
    source = { plan1: {} },
    settings = { sampleDays: 28 }
  session.start(source, settings)
  source.plan1.changed = true
  settings.sampleDays = 1
  expect(workers[0].postMessage.mock.calls[0][0]).toEqual({
    plan: { plan1: {} },
    settings: { sampleDays: 28 }
  })
  workers[0].onmessage({
    data: { type: 'progress', progress: { label: '预热19小时', fraction: 0.2 } }
  })
  time(20000)
  session.cancel()
  expect(workers[0].terminate).toHaveBeenCalledOnce()
  expect(state.bottleneck).toMatchObject({
    outcome: 'cancelled',
    progressLabel: '预热19小时',
    silence: { seconds: 20 }
  })
  session.start(source, settings)
  workers[0].onmessage({ data: { type: 'complete', result: { success: true, wrong: true } } })
  expect(state.running).toBe(true)
  expect(state.result).toBeNull()
  workers[1].onmessage({ data: { type: 'complete', result: { success: true, diagnostics: [] } } })
  expect(state.running).toBe(false)
  expect(state.result.success).toBe(true)
  expect(workers[1].terminate).toHaveBeenCalledOnce()
})
it.each(['onerror', 'onmessageerror'])('releases failed workers via %s', (method) => {
  const { session, workers, state } = setup()
  session.start({}, {})
  workers[0][method]({ message: 'failed' })
  expect(state.running).toBe(false)
  expect(state.error).toBeTruthy()
  expect(workers[0].terminate).toHaveBeenCalledOnce()
})
it('handles creation failure and disposes without late updates', () => {
  const update = vi.fn(),
    failed = createIncomeSession({
      createWorker: () => {
        throw Error('unavailable')
      },
      update
    })
  failed.start({}, {})
  expect(update.mock.calls.at(-1)[0]).toMatchObject({ running: false, error: 'unavailable' })
  const { session, workers, state } = setup()
  session.start({}, {})
  session.dispose()
  workers[0].onmessage({ data: { type: 'complete', result: { success: true } } })
  expect(workers[0].terminate).toHaveBeenCalledOnce()
  expect(state.result).toBeNull()
})

it('omits retired training state from new worker and completed-result snapshots', () => {
  const { session, workers, state } = setup()
  const settings = { sampleDays: 28, masteryPlanPresent: true }
  session.start({}, settings)
  expect(workers[0].postMessage.mock.calls[0][0].settings).toEqual({ sampleDays: 28 })
  workers[0].onmessage({ data: { type: 'complete', result: { success: true } } })
  expect(state.input.settings).toEqual({ sampleDays: 28 })
  expect(settings.masteryPlanPresent).toBe(true)
})

it('retries initialization once with the same random draw and ignores the abandoned worker', () => {
  const fast = { postMessage: vi.fn(), terminate: vi.fn() }
  const legacy = { postMessage: vi.fn(), terminate: vi.fn() }
  const state = {}
  const session = createIncomeSession({
    createFastWorker: () => fast,
    createWorker: () => legacy,
    update: (patch) => Object.assign(state, patch)
  })
  session.start({ plan1: {} }, { expectationMode: false, fixedSeed: 0 })
  fast.onerror({ message: 'module unavailable' })
  expect(fast.terminate).toHaveBeenCalledOnce()
  expect(legacy.postMessage).toHaveBeenCalledWith(fast.postMessage.mock.calls[0][0])
  expect(state.input.settings.seed).toBe(0)
  fast.onmessage({ data: { type: 'error', error: 'late' } })
  expect(state.running).toBe(true)
  legacy.onmessage({ data: { type: 'complete', result: { success: true } } })
  expect(state.result.success).toBe(true)
  expect(legacy.terminate).toHaveBeenCalledOnce()
})

it('shares compiled code across dialogs and keeps it out of saved and fallback inputs', () => {
  const fast = []
  const legacy = { postMessage: vi.fn(), terminate: vi.fn() }
  const state = {}
  const options = {
    createFastWorker() {
      const worker = { postMessage: vi.fn(), terminate: vi.fn() }
      fast.push(worker)
      return worker
    },
    createWorker: () => legacy,
    update: (patch) => Object.assign(state, patch)
  }
  const first = createIncomeSession(options)
  first.start({}, { sampleDays: 14 })
  const wasmModule = new WebAssembly.Module(new Uint8Array([0, 97, 115, 109, 1, 0, 0, 0]))
  fast[0].onmessage({ data: { type: 'progress', progress: { label: '演算中' }, wasmModule } })
  fast[0].onmessage({ data: { type: 'complete', result: { success: true } } })
  expect(fast[0].terminate).toHaveBeenCalledOnce()
  expect(state.input).not.toHaveProperty('wasmModule')
  first.dispose()

  const next = createIncomeSession(options)
  next.start({}, { expectationMode: false, fixedSeed: 0 })
  expect(fast[1].postMessage.mock.calls[0][0].wasmModule).toBe(wasmModule)
  expect(state.input).not.toHaveProperty('wasmModule')
  fast[1].onerror({ message: 'initialization failed' })
  expect(legacy.postMessage).toHaveBeenCalledWith(state.input)
  expect(state.input.settings.seed).toBe(0)
  next.cancel()
  next.start({}, {})
  expect(fast[2].postMessage.mock.calls[0][0]).not.toHaveProperty('wasmModule')
  next.dispose()
})

it('does not retry cancellation or calculation errors and respects explicit legacy selection', () => {
  const workers = []
  const createWorker = vi.fn(() => ({ postMessage: vi.fn(), terminate: vi.fn() }))
  const session = createIncomeSession({
    createWorker,
    createFastWorker: () => {
      const worker = { postMessage: vi.fn(), terminate: vi.fn() }
      workers.push(worker)
      return worker
    },
    update() {}
  })
  session.start({}, {})
  session.cancel()
  workers[0].onerror({})
  session.start({}, {})
  workers[1].onmessage({ data: { type: 'progress', progress: { label: '演算中' } } })
  workers[1].onmessage({ data: { type: 'error', error: '多裁缝' } })
  expect(createWorker).not.toHaveBeenCalled()
  session.start({}, {}, false)
  expect(createWorker).toHaveBeenCalledOnce()
  expect(workers).toHaveLength(2)
  session.dispose()
})

it('starts relay workers from a local module and releases each entry even on early cancellation', async () => {
  const page = new URL('https://instance.example/')
  const remote = 'https://assets.example/income.js'
  const entries = []
  const revoke = vi.spyOn(URL, 'revokeObjectURL')
  const create = vi.spyOn(URL, 'createObjectURL')
  vi.stubGlobal('location', page)
  vi.stubGlobal(
    'Worker',
    class {
      constructor(url, options) {
        entries.push({ url, options })
      }
      postMessage() {}
      terminate() {}
    }
  )
  try {
    const session = createIncomeSession({
      createWorker: () => createIncomeWorker(remote),
      createFastWorker: () => createIncomeWorker(page.href + 'income.js'),
      update() {}
    })
    session.start({}, {})
    expect(entries[0].url.href).toBe(page.href + 'income.js')
    expect(create).not.toHaveBeenCalled()
    entries.length = 0
    session.cancel()
    session.start({}, {}, false)
    session.cancel()
    expect(entries[0].options.type).toBe('module')
    expect(entries[0].url).toBe(create.mock.results[0].value)
    expect(await create.mock.calls[0][0].text()).toBe(`import "${remote}"`)
    expect(revoke).toHaveBeenCalledWith(entries[0].url)
  } finally {
    vi.unstubAllGlobals()
    revoke.mockRestore()
    create.mockRestore()
  }
})
