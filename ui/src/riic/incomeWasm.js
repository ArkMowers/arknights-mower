import wasmWorkerUrl from './incomeWasmWorker.js?worker&url'
import { createIncomeWorker } from './incomeWorkerFactory'

export function createFastWorker() {
  return createIncomeWorker(wasmWorkerUrl)
}
