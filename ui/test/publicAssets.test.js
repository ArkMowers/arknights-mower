import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import process from 'node:process'
import console from 'node:console'
import { execFileSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import { gunzipSync } from 'node:zlib'
import { afterEach, expect, it, vi } from 'vitest'
import { build, createLogger } from 'vite'
import { incrementalPublicAssets, preparePublicOutput } from '../scripts/publicAssets.js'
import { incomeEntry } from '../scripts/incomeEntry.js'
import { relayBuildId, relayBuildMetadata } from '../scripts/relayBuild.js'

const copyScript = fileURLToPath(new URL('../copy.js', import.meta.url))
const temporary = []
afterEach(() => {
  for (const directory of temporary.splice(0))
    fs.rmSync(directory, { recursive: true, force: true })
})

function fixture() {
  const directory = fs.mkdtempSync(
    path.join(fs.realpathSync(os.tmpdir()), 'mower-public-copy-test-')
  )
  temporary.push(directory)
  const root = path.join(directory, 'project', 'ui')
  const publicDir = path.join(root, 'public')
  const outDir = path.join(root, 'dist')
  fs.mkdirSync(publicDir, { recursive: true })
  function write(name, data) {
    const target = path.join(root, name)
    fs.mkdirSync(path.dirname(target), { recursive: true })
    fs.writeFileSync(target, data)
  }
  write('index.html', '<script type="module" src="/entry.js"></script>')
  write(
    'entry.js',
    'console.log("first"); new Worker(new URL("./worker.js", import.meta.url), { type: "module" })'
  )
  write('worker.js', 'self.onmessage = () => self.postMessage("ready")')
  write('public/avatar/unchanged.webp', 'image bytes')
  write('public/settings.json', '{"state":1}')
  write('public/removed.svg', '<svg/>')
  write('Mower入门指北.html', '<p>guide one</p>')
  write('src/pages/basement_skill/buffer.json', '{"buffer":1}')
  return { directory, root, publicDir, outDir, write }
}

async function runBuild(root, options = {}) {
  const logger = createLogger('silent')
  const info = vi.spyOn(logger, 'info')
  await build({
    configFile: false,
    root,
    resolve: options.resolve,
    customLogger: logger,
    plugins: [incrementalPublicAssets(), ...(options.plugins ?? [])],
    build: { minify: false, reportCompressedSize: false, ...options.build }
  })
  execFileSync(process.execPath, [copyScript], { cwd: root })
  return info.mock.calls.map(([message]) => message)
}

function text(root, name) {
  return fs.readFileSync(path.join(root, name), 'utf8')
}

function expectGzip(root, name, content) {
  expect(text(root, name)).toBe(content)
  expect(gunzipSync(fs.readFileSync(path.join(root, name + '.gz'))).toString()).toBe(content)
}

it.each([undefined, 'custom-dist'])(
  'publishes the current public bytes and relay ID to %s',
  async (outDir) => {
    const { root, write } = fixture()
    const project = path.dirname(root)
    for (const file of [
      'scripts/example.js',
      'manager/index.html',
      'copy.js',
      'package-lock.json',
      'vite.config.js',
      '../arknights_mower/data/riic/example.json',
      '../arknights_mower/data/building_skill.json',
      '../arknights_mower/data/recycling_model.json',
      '../native/riic/rust-toolchain.toml',
      '../native/riic/Cargo.toml',
      '../native/riic/Cargo.lock',
      '../native/riic/src/lib.rs',
      '../arknights_mower/data/skill_data.json',
      '../CHANGELOG.md'
    ])
      write(file, 'fixture')
    const output = path.join(root, outDir ?? 'dist')
    const options = { build: outDir ? { outDir } : {}, plugins: [relayBuildMetadata(project)] }
    function publishedId() {
      const { build } = JSON.parse(text(output, 'relay-ui.json'))
      expect(text(output, 'index.html')).toContain(`name="mower-relay-build" content="${build}"`)
      expect(build).toBe(relayBuildId(project))
      return build
    }
    await runBuild(root, options)
    const original = publishedId()
    const accelerated = incomeEntry(project, 'build', 'production', 'prebuilt')
    const legacy = incomeEntry(project, 'build', 'production', 'ts')
    expect(relayBuildId(project, accelerated.engine)).toBe(original)
    const legacyId = relayBuildId(project, legacy.engine)
    expect(legacyId).not.toBe(original)
    await runBuild(root, { ...options, plugins: [relayBuildMetadata(project, legacy.engine)] })
    expect(JSON.parse(text(output, 'relay-ui.json')).build).toBe(legacyId)
    write('../native/riic/src/lib.rs', 'fn run() {}\r\n')
    const wasmSource = relayBuildId(project)
    expect(wasmSource).not.toBe(original)
    write('../native/riic/src/lib.rs', 'fn run() {}\n')
    expect(relayBuildId(project)).toBe(wasmSource)
    write('../arknights_mower/data/skill_data.json', '{"items":{}}')
    const before = relayBuildId(project)
    expect(before).not.toBe(wasmSource)
    const source = path.join(root, 'public/settings.json')
    const { atime, mtime } = fs.statSync(source)
    write('public/settings.json', '{"state":2}')
    fs.utimesSync(source, atime, mtime)
    write('public/added.json', '{"new":1}')
    fs.unlinkSync(path.join(root, 'public/removed.svg'))
    await runBuild(root, options)
    expect(publishedId()).not.toBe(before)
    expect(text(output, 'settings.json')).toBe('{"state":2}')
    expect(text(output, 'added.json')).toBe('{"new":1}')
    expect(fs.existsSync(path.join(output, 'removed.svg'))).toBe(false)
    if (!outDir) expectGzip(output, 'settings.json', '{"state":2}')

    write(
      'entry.js',
      'import "./src/compiled.js"; new Worker(new URL("./src/worker.js", import.meta.url), { type: "module" })'
    )
    write('src/compiled.js', 'console.log("entry-version-a")')
    write('src/worker.js', 'self.postMessage("worker-version-a")')
    const compiledId = relayBuildId(project)
    await runBuild(root, {
      ...options,
      plugins: [
        ...options.plugins,
        {
          name: 'edit-after-bundling',
          buildEnd() {
            write('src/compiled.js', 'console.log("entry-version-b")')
            write('src/worker.js', 'self.postMessage("worker-version-b")')
          },
          renderStart: {
            order: 'post',
            handler() {
              write('public/settings.json', '{"state":3}')
            }
          }
        }
      ]
    })
    expect(JSON.parse(text(output, 'relay-ui.json')).build).toBe(compiledId)
    expect(text(output, 'index.html')).toContain(compiledId)
    const scripts = fs
      .readdirSync(path.join(output, 'assets'))
      .filter((name) => name.endsWith('.js'))
      .map((name) => text(output, `assets/${name}`))
      .join('\n')
    expect(scripts).toContain('entry-version-a')
    expect(scripts).toContain('worker-version-a')
    expect(scripts).not.toContain('version-b')
    expect(text(output, 'settings.json')).toBe('{"state":2}')
    await runBuild(root, options)
    expect(publishedId()).not.toBe(compiledId)
  }
)

it('builds complete cold and repeated outputs while copying only changed public bytes', async () => {
  const { root, outDir, write } = fixture()
  expect(await runBuild(root)).toContainEqual(expect.stringContaining('3 copied, 0 unchanged'))
  const firstEntry = text(outDir, 'index.html')
    .match(/\/assets\/[^" ]+\.js/)[0]
    .slice(1)
  const image = path.join(outDir, 'avatar/unchanged.webp')
  fs.utimesSync(image, new Date(2000, 0, 1), new Date(2000, 0, 1))
  const imageTime = fs.statSync(image).mtimeMs
  expect(await runBuild(root)).toContainEqual(expect.stringContaining('0 copied, 3 unchanged'))
  expect(fs.statSync(image).mtimeMs).toBe(imageTime)

  const source = path.join(root, 'public/settings.json')
  const originalTime = fs.statSync(source)
  write('public/settings.json', '{"state":2}')
  fs.utimesSync(source, originalTime.atime, originalTime.mtime)
  write('public/new.json', '{"added":true}')
  fs.unlinkSync(path.join(root, 'public/removed.svg'))
  write('dist/assets/entry-fixed.js', 'stale chunk')
  write('dist/assets/entry-fixed.js.gz', 'stale compressed chunk')
  write('dist/obsolete/deep/stale.json', 'stale output')
  write('entry.js', 'console.log("second")')
  expect(await runBuild(root)).toContainEqual(expect.stringContaining('2 copied, 1 unchanged'))
  expect(fs.statSync(image).mtimeMs).toBe(imageTime)
  expectGzip(outDir, 'settings.json', '{"state":2}')
  expectGzip(outDir, 'new.json', '{"added":true}')
  for (const name of [
    'removed.svg',
    'removed.svg.gz',
    firstEntry,
    firstEntry + '.gz',
    'assets/entry-fixed.js',
    'assets/entry-fixed.js.gz',
    'obsolete'
  ]) {
    expect(fs.existsSync(path.join(outDir, name))).toBe(false)
  }
  expectGzip(outDir, 'docs/Mower入门指北.html', '<p>guide one</p>')
  expectGzip(outDir, 'pages/basement_skill/buffer.json', '{"buffer":1}')
  write('Mower入门指北.html', '<p>guide two</p>')
  write('src/pages/basement_skill/buffer.json', '{"buffer":2}')
  execFileSync(process.execPath, [copyScript], { cwd: root })
  expectGzip(outDir, 'docs/Mower入门指北.html', '<p>guide two</p>')
  expectGzip(outDir, 'pages/basement_skill/buffer.json', '{"buffer":2}')
  expect(fs.existsSync(path.join(outDir, '.cache'))).toBe(false)
  expect(text(outDir, 'index.html')).not.toContain(root)
})

it('recovers complete output after a build fails following public preparation', async () => {
  const { root, outDir, write } = fixture()
  write('dist/avatar/unchanged.webp', 'incomplete copy')
  const failure = {
    name: 'fixture-failure',
    renderStart: {
      order: 'post',
      handler() {
        throw new Error('fixture failure')
      }
    }
  }
  await expect(runBuild(root, { plugins: [failure] })).rejects.toThrow('fixture failure')
  await runBuild(root)
  expect(text(outDir, 'avatar/unchanged.webp')).toBe('image bytes')
  expectGzip(outDir, 'settings.json', '{"state":1}')
  expectGzip(outDir, 'docs/Mower入门指北.html', '<p>guide one</p>')
  expectGzip(outDir, 'pages/basement_skill/buffer.json', '{"buffer":1}')
  expect(text(outDir, 'index.html')).toContain('/assets/')
})

it.each(['output', 'parent', 'root', 'ancestor', 'missing-target'])(
  'refuses a linked %s before touching its target',
  (kind) => {
    const { root, publicDir, outDir, directory } = fixture()
    const outside = path.join(directory, 'outside')
    fs.mkdirSync(outside)
    fs.writeFileSync(path.join(outside, 'sentinel'), 'keep')
    let actualRoot = root
    let actualOutput = outDir
    if (kind === 'output') fs.symlinkSync(outside, outDir, 'junction')
    else if (kind === 'missing-target')
      fs.symlinkSync(path.join(outside, 'missing'), outDir, 'junction')
    else if (kind === 'parent') {
      fs.symlinkSync(outside, path.join(root, 'linked'), 'junction')
      actualOutput = path.join(root, 'linked/dist')
    } else if (kind === 'root') {
      actualRoot = path.join(directory, 'linked-project')
      fs.symlinkSync(root, actualRoot, 'junction')
      actualOutput = path.join(actualRoot, 'dist')
    } else {
      const parent = path.join(directory, 'linked-parent')
      fs.symlinkSync(directory, parent, 'junction')
      actualRoot = path.join(parent, 'project')
      actualOutput = path.join(actualRoot, 'dist')
    }
    expect(() =>
      preparePublicOutput({
        root: actualRoot,
        publicDir:
          kind === 'root' || kind === 'ancestor' ? path.join(actualRoot, 'public') : publicDir,
        outDir: actualOutput
      })
    ).toThrow('directory link')
    expect(text(outside, 'sentinel')).toBe('keep')
  }
)

it('removes output links without traversing the linked directory', () => {
  const { root, publicDir, outDir, directory } = fixture()
  const outside = path.join(directory, 'outside')
  fs.mkdirSync(outside)
  fs.writeFileSync(path.join(outside, 'sentinel'), 'keep')
  fs.mkdirSync(outDir)
  fs.symlinkSync(outside, path.join(outDir, 'avatar'), 'junction')
  preparePublicOutput({ root, publicDir, outDir })
  expect(text(outside, 'sentinel')).toBe('keep')
  expect(text(outDir, 'avatar/unchanged.webp')).toBe('image bytes')
  expect(fs.lstatSync(path.join(outDir, 'avatar')).isSymbolicLink()).toBe(false)
})

it.each(['file', 'directory'])('preserves a root .git %s like Vite output cleanup', (kind) => {
  const { root, publicDir, outDir, write } = fixture()
  const name = kind === 'file' ? '.git' : '.git/HEAD'
  write(`dist/${name}`, 'keep git metadata')
  preparePublicOutput({ root, publicDir, outDir })
  expect(text(outDir, name)).toBe('keep git metadata')
})

it('retains Vite public copying for a custom output directory', async () => {
  const { root } = fixture()
  await runBuild(root, { build: { outDir: 'custom-dist' } })
  expect(text(path.join(root, 'custom-dist'), 'avatar/unchanged.webp')).toBe('image bytes')
})

it.each(['root', 'nested'])('builds linked public %s assets like Vite', async (kind) => {
  const { root, directory, publicDir, outDir } = fixture()
  const shared = path.join(directory, 'shared-assets')
  if (kind === 'root') fs.renameSync(publicDir, shared)
  else fs.mkdirSync(shared)
  fs.writeFileSync(path.join(shared, 'shared.json'), '{"shared":1}')
  fs.symlinkSync(shared, kind === 'root' ? publicDir : path.join(publicDir, 'shared'), 'junction')
  const name = kind === 'root' ? 'shared.json' : 'shared/shared.json'

  await runBuild(root, { build: { emptyOutDir: true } })
  expectGzip(outDir, name, '{"shared":1}')
  await runBuild(root)
  expectGzip(outDir, name, '{"shared":1}')
  fs.writeFileSync(path.join(shared, 'shared.json'), '{"shared":2}')
  await runBuild(root)
  expectGzip(outDir, name, '{"shared":2}')
})

it.each([false, true])(
  'builds a linked project with preserveSymlinks=%s',
  async (preserveSymlinks) => {
    const { root, directory, outDir } = fixture()
    const linkedRoot = path.join(directory, 'linked-project')
    fs.symlinkSync(root, linkedRoot, 'junction')
    let resolvedRoot
    const messages = await runBuild(linkedRoot, {
      resolve: { preserveSymlinks },
      plugins: [
        {
          name: 'fixture-root',
          configResolved(config) {
            resolvedRoot = config.root
          }
        }
      ]
    })
    expect(path.relative(preserveSymlinks ? linkedRoot : fs.realpathSync(root), resolvedRoot)).toBe(
      ''
    )
    if (preserveSymlinks)
      expect(messages).not.toContainEqual(expect.stringContaining('Public assets:'))
    else expect(messages).toContainEqual(expect.stringContaining('3 copied, 0 unchanged'))
    expect(text(outDir, 'avatar/unchanged.webp')).toBe('image bytes')
    expect(text(outDir, 'index.html')).toContain('/assets/')
    expectGzip(outDir, 'pages/basement_skill/buffer.json', '{"buffer":1}')
  }
)

it('only allows a local automatic fallback when the Rust build is unavailable', () => {
  const { root } = fixture()
  // There is no native project in this fixture. The missing cwd prevents
  // spawn from running Cargo even on a machine with Rust installed.
  const warning = vi.spyOn(console, 'warn').mockImplementation(() => {})
  try {
    vi.stubEnv('GITHUB_ACTIONS', 'false')
    expect(incomeEntry(root, 'build', 'production', 'auto')).toEqual(
      incomeEntry(root, 'build', 'production', 'ts')
    )
    vi.stubEnv('GITHUB_ACTIONS', 'true')
    expect(() => incomeEntry(root, 'build', 'production', 'auto')).toThrow()
  } finally {
    vi.unstubAllEnvs()
    warning.mockRestore()
  }
})
