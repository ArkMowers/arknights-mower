import legacyUrl from './incomeWorker.js?worker&url'

export function createLegacyWorker() {
  return createIncomeWorker(legacyUrl)
}

// A relay page imports the UI from a different origin. Worker constructors
// require a same-origin entry, but module imports can load the published assets.
export function createIncomeWorker(source) {
  const url = new URL(source, import.meta.url)
  const origin = globalThis.location?.origin
  if (!origin || url.origin === origin) return new Worker(url, { type: 'module' })
  const entry = new Blob([`import ${JSON.stringify(url.href)}`], { type: 'text/javascript' })
  const local = URL.createObjectURL(entry)
  try {
    const worker = new Worker(local, { type: 'module' })
    const terminate = worker.terminate.bind(worker)
    // The session terminates its Worker on completion, error and cancellation.
    worker.terminate = () => {
      URL.revokeObjectURL(local)
      terminate()
    }
    return worker
  } catch (error) {
    URL.revokeObjectURL(local)
    throw error
  }
}
