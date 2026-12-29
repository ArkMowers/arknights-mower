import wasmUrl from '../../../native/riic/target/wasm32-unknown-unknown/release/mower_riic.wasm?url'
import { readRecorded, reply } from './incomeWasmReport'
import { packIncomeResult } from './incomeTransfer'

const encoder = new TextEncoder()

function encode(data) {
  return encoder.encode(
    JSON.stringify(data, (_, value) => {
      if (typeof value === 'number' && !Number.isFinite(value))
        throw new TypeError('演算输入含非有限数值')
      return value
    })
  )
}

export async function loadIncomeEngine(wasm) {
  const loaded = await WebAssembly.instantiate(wasm)
  const lib = (loaded.instance ?? loaded).exports
  if (lib.riic_abi_version() !== 2) throw new Error('收益演算模块版本不兼容')
  const session = lib.riic_new()
  if (!session) throw new Error('无法创建演算会话')

  function execute(bytes, operation) {
    // Any allocation can grow memory and invalidate all previously created views.
    if (bytes.byteLength > 0x7fffffff) throw new RangeError('演算输入超出 Wasm 缓冲区上限')
    const input = lib.riic_prepare(session, bytes.byteLength) >>> 0
    if (!input) throw new Error('无法分配演算输入缓冲区')
    if (input + bytes.byteLength > lib.memory.buffer.byteLength)
      throw new WebAssembly.RuntimeError('演算输入缓冲区无效')
    new Uint8Array(lib.memory.buffer, input, bytes.byteLength).set(bytes)
    const length = lib.riic_execute(session, operation) >>> 0
    if (!length) throw new WebAssembly.RuntimeError('演算引擎异常')
    const output = lib.riic_output(session) >>> 0
    if (!output || output + length > lib.memory.buffer.byteLength)
      throw new WebAssembly.RuntimeError('演算输出缓冲区无效')
    try {
      const data = new Uint8Array(lib.memory.buffer, output, length)
      return operation === 3 ? readRecorded(data) : reply(data)
    } finally {
      lib.riic_prepare(session, 0)
    }
  }

  execute(new Uint8Array(), 0)
  return (input) => execute(encode(input), 3)
}

async function download() {
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), 30000)
  try {
    const response = await fetch(wasmUrl, { signal: controller.signal })
    if (!response.ok) throw new Error('无法加载演算模块')
    return await response.arrayBuffer()
  } finally {
    clearTimeout(timer)
  }
}

function started(wasmModule) {
  const message = { type: 'progress', progress: { label: '正在演算排班和生产' } }
  try {
    self.postMessage({ ...message, wasmModule })
  } catch (error) {
    // Some WebViews allow local Wasm execution but cannot clone a module.
    if (error.name !== 'DataCloneError') throw error
    self.postMessage(message)
  }
}

// One Worker owns one run. Terminating it releases the instance and can
// interrupt a synchronous Wasm call without waiting for another message.
self.onmessage = async ({ data }) => {
  try {
    const { wasmModule, ...input } = data
    const compiled = wasmModule ?? (await WebAssembly.compile(await download()))
    const simulate = await loadIncomeEngine(compiled)
    started(wasmModule ? undefined : compiled)
    const result = simulate(input)
    self.postMessage({ type: 'progress', progress: { label: '正在整理收益报告' } })
    self.postMessage({ type: 'complete', result }, packIncomeResult(result))
  } catch (error) {
    self.postMessage({ type: 'error', error: error.message || String(error) })
  }
}
