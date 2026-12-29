import console from 'node:console'
import { spawnSync } from 'node:child_process'
import { resolve } from 'node:path'
import process from 'node:process'

// Select the entry for this build. A failed build must never reuse stale Wasm.
export function incomeEntry(root, command, mode, engine = process.env.MOWER_RIIC_ENGINE || 'auto') {
  const legacy = { entry: resolve(root, 'ui/src/riic/incomeTsOnly.js'), engine: 'ts' }
  if (!['auto', 'ts', 'wasm', 'prebuilt'].includes(engine))
    throw Error('MOWER_RIIC_ENGINE must be auto, ts, wasm or prebuilt')
  if (mode === 'test' || engine === 'ts' || (command !== 'build' && engine === 'auto'))
    return legacy
  const wasm = { entry: resolve(root, 'ui/src/riic/incomeWasm.js'), engine: 'wasm' }
  if (engine === 'prebuilt') return wasm
  const cwd = resolve(root, 'native/riic')
  const build = spawnSync(
    'cargo',
    [
      'build',
      '--locked',
      '--release',
      '--lib',
      '--target',
      'wasm32-unknown-unknown',
      '--target-dir',
      'target'
    ],
    { cwd, windowsHide: true, stdio: 'inherit', timeout: 600000 }
  )
  if (build.error || build.status !== 0) {
    // The relay publisher computes the default Wasm ID before building.
    // Official and nightly builds must not publish a fallback under that ID.
    if (engine === 'wasm' || (mode === 'production' && process.env.GITHUB_ACTIONS === 'true'))
      throw build.error ?? Error('cargo build failed')
    console.warn('[income] 加速模块未编译，使用旧版模拟。', build.error?.message ?? '')
    return legacy
  }
  return wasm
}
