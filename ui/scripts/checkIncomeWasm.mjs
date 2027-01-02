// Exercise the emitted workers, including Vite's asset URLs and transferable blocks.
import assert from 'node:assert/strict'
import { readFile, readdir } from 'node:fs/promises'
import { fileURLToPath, URL } from 'node:url'
import console from 'node:console'
const { Response, structuredClone, WebAssembly } = globalThis

const assets = new URL('../dist/assets/', import.meta.url)
const names = await readdir(assets)
const plan = JSON.parse(
  await readFile(new URL('../src/riic/fixtures/income-21trade-3proviso.json', import.meta.url))
)
plan.advanced_settings.drone_room = 'room_3_3'

async function worker(name) {
  const filename = names.find((file) => file.startsWith(name + '-') && file.endsWith('.js'))
  assert.ok(filename, 'Missing ' + name)
  const url = new URL(filename, assets)
  globalThis.self = globalThis
  // A relay starts the Worker from a local Blob. The Wasm asset must still
  // resolve relative to the imported Worker module.
  globalThis.location = new URL('blob:https://instance.example/worker')
  let downloads = 0
  globalThis.fetch = async (asset) => {
    downloads++
    const wasm = new URL(asset, url)
    assert.equal(new URL('.', wasm).href, assets.href)
    assert.match(wasm.pathname, /mower_riic-[^/]+\.wasm$/)
    return new Response(await readFile(fileURLToPath(wasm)))
  }
  await import(url.href)
  const run = globalThis.onmessage
  assert.equal(typeof run, 'function')
  let wasmModule
  return async (settings) => {
    let result
    globalThis.postMessage = (message, transfer) => {
      if (message.type === 'progress') {
        if (message.wasmModule) wasmModule = structuredClone(message.wasmModule)
        return
      }
      assert.equal(message.type, 'complete', message.error)
      assert.ok(message.result.success, message.result.error)
      result = structuredClone(message.result, { transfer })
    }
    const input = { plan, settings }
    if (wasmModule) input.wasmModule = wasmModule
    await run({ data: structuredClone(input) })
    if (name === 'incomeWasmWorker') {
      assert.ok(wasmModule instanceof WebAssembly.Module)
      assert.equal(downloads, 1)
    }
    assert.ok(result.simulationReport.segments.blocks[0].values.length)
    assert.ok(result.timelineData)
    assert.ok(Math.abs(result.observedHours - 24) < 1e-6)
    return result
  }
}

const legacy = await worker('incomeWorker')
const accelerated = await worker('incomeWasmWorker')
for (const expectationMode of [true, false]) {
  const settings = {
    warmupDays: 0,
    sampleDays: 1,
    operatorMode: 'maximum',
    weightMode: 'custom',
    inventorySource: 'manual',
    finiteInventory: false,
    allowMaterialDebt: true,
    productionWeights: { exp: 1, gold: 0.8, orders: 0.2, fragments: 0, orundum: 0 },
    expectationMode,
    ...(expectationMode ? {} : { seed: 0 })
  }
  const reference = await legacy(settings)
  const result = await accelerated(settings)
  for (const field of ['exp', 'goldCount', 'orderLmd', 'totalScore82']) {
    const expected = reference.summary[field]
    const actual = result.summary[field]
    assert.ok(Math.abs(expected - actual) < 1e-5, field + ' ' + actual + ' / ' + expected)
  }
  if (!expectationMode) assert.deepEqual(result.orderDistribution, reference.orderDistribution)
  else {
    const rows = reference.orderDistribution.rows
    for (const [index, row] of rows.entries()) {
      const measured = result.orderDistribution.rows[index]
      assert.equal(row.gold, measured.gold)
      assert.ok(Math.abs(row.count - measured.count) < 1e-6)
    }
  }
  console.log('Verified income workers', { expectationMode, score: result.summary.totalScore82 })
}
