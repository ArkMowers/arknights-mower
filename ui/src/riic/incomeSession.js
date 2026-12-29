import { createCalculationBottleneckTracker } from './vendor/workbench/calculationBottlenecks'
import { restoreIncomeResult } from './incomeTransfer'
import { incomeSeed } from './income'

// A worker factory identifies one bundled engine. Share its compiled code
// across dialogs without retaining any Worker, memory, plan or random seed.
const compiledEngines = new WeakMap()

// A run owns its worker and observations; completed results keep their input snapshot.
export function createIncomeSession({
  createWorker,
  createFastWorker,
  update,
  now = () => performance.now()
}) {
  let worker = null
  let tracker
  let started = 0
  let input
  const elapsed = () => (now() - started) / 1000
  function finish(outcome, result, error) {
    const active = worker
    worker = null
    active?.terminate()
    update({
      running: false,
      result,
      error,
      input,
      bottleneck: tracker?.finish({
        outcome,
        elapsedSeconds: elapsed(),
        error,
        diagnostics: result?.diagnostics
      })
    })
  }
  function progress(value) {
    tracker.observe(value, elapsed())
    update({ progress: value })
  }
  function launch(fast) {
    let initializing = !!fast
    function fail(message) {
      if (!initializing) return finish('failed', null, message)
      compiledEngines.delete(fast)
      // Only initialization may switch engines. Preserve the validated input
      // and the random seed, and ignore late events from the first Worker.
      const previous = worker
      worker = null
      previous?.terminate()
      progress({ label: '加速模块加载失败，已切换至旧版模拟', fraction: 0 })
      launch(null)
    }
    try {
      const current = (fast || createWorker)()
      worker = current
      current.onmessage = ({ data }) => {
        if (worker !== current) return
        if (data.type === 'progress') {
          if (initializing && data.wasmModule) compiledEngines.set(fast, data.wasmModule)
          initializing = false
          progress(data.progress)
        } else if (data.type === 'complete') {
          try {
            restoreIncomeResult(data.result)
          } catch (error) {
            finish('failed', null, error.message)
            return
          }
          finish(data.result.success ? 'completed' : 'failed', data.result, data.result.error)
        } else if (data.type === 'error') fail(data.error)
      }
      current.onerror = (e) => {
        if (worker === current) fail(e.message || '后台演算失败')
      }
      current.onmessageerror = () => {
        if (worker === current) fail('演算结果传输失败')
      }
      const wasmModule = fast && compiledEngines.get(fast)
      current.postMessage(wasmModule ? { ...input, wasmModule } : input)
    } catch (error) {
      fail(error.message || String(error))
    }
  }
  return {
    start(plan, settings, fast = true) {
      if (worker) return false
      input = JSON.parse(JSON.stringify({ plan, settings }))
      delete input.settings.masteryPlanPresent
      if (!(input.settings.expectationMode ?? input.settings.seed === undefined))
        input.settings.seed = incomeSeed(input.settings)
      tracker = createCalculationBottleneckTracker()
      started = now()
      update({ running: true, result: null, error: null, bottleneck: null, progress: null, input })
      launch(fast ? createFastWorker : null)
      return true
    },
    cancel() {
      if (worker) finish('cancelled', null, '演算已停止，可修改参数后重试')
    },
    dispose() {
      const active = worker
      worker = null
      active?.terminate()
    }
  }
}
