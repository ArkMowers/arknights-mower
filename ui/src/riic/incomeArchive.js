import { pendingIncomePacket, restoreIncomeResult } from './incomeTransfer'
import { toRaw } from 'vue'
import { incomeManufacturingCosts } from './incomeManufacturingCosts'

const DATABASE = 'mower-income-results'
const STORE = 'results'
const KEY = 'latest'
const VERSION = 1
const PACKED_VERSION = 3
let pending = Promise.resolve()

function openDatabase() {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open(DATABASE, 1)
    let settled = false
    const timer = setTimeout(() => fail(new Error('收益记录存储等待超时')), 5000)
    function fail(error) {
      if (settled) return
      settled = true
      clearTimeout(timer)
      reject(error)
    }
    request.onupgradeneeded = () => {
      if (!request.result.objectStoreNames.contains(STORE)) request.result.createObjectStore(STORE)
    }
    request.onerror = () => fail(request.error)
    request.onblocked = () => fail(new Error('收益记录存储被其他窗口占用'))
    request.onsuccess = () => {
      if (settled) return request.result.close()
      settled = true
      clearTimeout(timer)
      resolve(request.result)
    }
  })
}
function access(mode, action) {
  const task = pending
    .catch(() => {})
    .then(async () => {
      const db = await openDatabase()
      try {
        return await new Promise((resolve, reject) => {
          const tx = db.transaction(STORE, mode)
          const request = action(tx.objectStore(STORE))
          tx.oncomplete = () => resolve(request.result)
          tx.onabort = () => reject(tx.error || new Error('收益记录存储已中止'))
          tx.onerror = () => reject(tx.error)
        })
      } finally {
        db.close()
      }
    })
  // Keep the serialization barrier without retaining the previous large record.
  pending = task.then(
    () => {},
    () => {}
  )
  return task
}
export async function loadIncomeArchive() {
  const record = await access('readonly', (store) => store.get(KEY))
  if (!record) return null
  if (
    ![VERSION, 2, PACKED_VERSION].includes(record.version) ||
    !record.result?.success ||
    !record.input?.plan ||
    !record.input?.settings ||
    !(record.snapshot?.image instanceof Blob) ||
    !record.snapshot?.plan ||
    !Array.isArray(record.progressLog)
  )
    throw new Error('已保存的收益记录格式不兼容')
  const blocks = record.result.simulationReport?.segments?.blocks
  if (record.version === PACKED_VERSION && Array.isArray(blocks)) {
    await Promise.all(
      blocks.map(async (block) => {
        if (!(block?.values instanceof Blob) || block.values.size % 8)
          throw new Error('演算分段数据格式不兼容')
        block.values = new Float64Array(await block.values.arrayBuffer())
      })
    )
  }
  if (record.version !== VERSION) restoreIncomeResult(record.result)
  const summary = record.result.summary
  // Older records can lack costs. Current records have already computed
  // them, including the warmup cut in potential production mode.
  if (summary) {
    const keys = ['lmdConsumed', 'orirockConsumed', 'deviceConsumed']
    const costs = keys.every((key) => Object.hasOwn(summary, key))
      ? Object.fromEntries(keys.map((key) => [key, summary[key]]))
      : incomeManufacturingCosts(record.result.simulationReport)
    if (costs) record.result.summary = { ...costs, ...summary }
  }
  return record
}
export function saveIncomeArchive(record) {
  // IndexedDB commits the result and its original image/plan in one transaction.
  const packed =
    pendingIncomePacket(toRaw(record.result?.simulationReport), 'segments') ||
    pendingIncomePacket(toRaw(record.result?.simulationReport?.production), 'events') ||
    pendingIncomePacket(toRaw(record.result), 'timelineData')
  const plain = detachArchive({ ...record, version: packed ? PACKED_VERSION : VERSION })
  return access('readwrite', (store) => {
    const current = store.get(KEY)
    current.onsuccess = () => {
      // Closing an older result in another tab must not replace a newer completed run.
      if (current.result?.savedAt > plain.savedAt) return
      store.put(plain, KEY)
    }
    return current
  })
}
// Remove nested Vue proxies without expanding shared simulation data into a JSON string.
function detachArchive(value, seen = new WeakMap()) {
  if (value === null || typeof value !== 'object') return value
  const raw = toRaw(value)
  if (raw instanceof Blob) return raw
  if (seen.has(raw)) return seen.get(raw)
  const copy = Array.isArray(raw) ? [] : {}
  seen.set(raw, copy)
  for (const key of Object.keys(raw)) {
    // Keep deferred tables in their encoded form during the snapshot.
    const packet =
      (key === 'segments' || key === 'timelineData' || key === 'events' || key === 'ledger') &&
      pendingIncomePacket(raw, key)
    if (packet && key === 'segments') {
      copy[key] = {
        ...packet,
        blocks: packet.blocks.map((block) => ({ ...block, values: new Blob([block.values]) }))
      }
    } else if (packet && key === 'events') {
      // The buffer and templates stay private. Other events can also occur
      // in the event log, so use the same identity map for their snapshots.
      copy[key] = { ...packet, other: detachArchive(packet.other, seen) }
    } else if (packet && key === 'ledger') copy[key] = detachArchive(packet, seen)
    else copy[key] = packet || detachArchive(raw[key], seen)
  }
  return copy
}
