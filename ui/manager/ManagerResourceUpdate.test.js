import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { setup as setupCssRenderSsr } from '@css-render/vue3-ssr'
import { createSSRApp, effectScope, shallowReactive } from 'vue'
import { renderToString } from 'vue/server-renderer'
import ManagerResourceUpdate from './ManagerResourceUpdate.vue'
import ManagerTools from './ManagerTools.vue'

const hooks = vi.hoisted(() => ({ mounted: [], unmounted: [] }))
vi.mock('vue', async (original) => ({
  ...(await original()),
  useSSRContext: () => ({ modules: new Set() }),
  onMounted: (callback) => hooks.mounted.push(callback),
  onUnmounted: (callback) => hooks.unmounted.push(callback)
}))

describe('manager resource updates', () => {
  let api, view, scope, props
  beforeEach(() => {
    vi.useFakeTimers()
    hooks.mounted = []
    hooks.unmounted = []
    api = {
      get_resource_version: vi.fn(async (local) => ({
        current_version: 'installed',
        remote_version: local ? '' : 'v2026.08.23-aaaaaaa',
        update_available: local ? null : true
      })),
      get_resource_update_status: vi.fn(async () => ({ status: 'idle' })),
      start_resource_update: vi.fn(async () => ({ status: 'running' })),
      install_local_resource: vi.fn(async () => null)
    }
    props = shallowReactive({ api, disabled: false })
    scope = effectScope()
  })
  async function mount() {
    view = scope.run(() => ManagerResourceUpdate.setup(props, { expose() {} }))
    await Promise.all(hooks.mounted.map((callback) => callback()))
  }
  afterEach(() => {
    hooks.unmounted.forEach((callback) => callback())
    scope.stop()
    vi.useRealTimers()
  })
  it('opens the resource controls from their own maintenance tab', async () => {
    const tools = scope.run(() => ManagerTools.setup({ api }, { expose() {} }))
    tools.changeTab('resource')
    const app = createSSRApp({ ...ManagerTools, setup: () => tools }, { api })
    setupCssRenderSsr(app)
    const html = await renderToString(app)
    expect(html).toContain('资源更新')
    expect(html).toContain('选择并安装本地资源包')
    expect(html).toContain('检查更新')
    expect(html).not.toContain('下载并安装')
  })
  it('reads locally on open and installs only after an available update and an explicit click', async () => {
    await mount()
    expect(api.get_resource_version).toHaveBeenCalledExactlyOnceWith(true)
    await view.install()
    await view.check()
    expect(api.get_resource_version).toHaveBeenLastCalledWith(false)
    expect(api.start_resource_update).not.toHaveBeenCalled()
    expect(view.canInstall.value).toBe(true)
    await view.install()
    await view.install()
    expect(api.start_resource_update).toHaveBeenCalledExactlyOnceWith('v2026.08.23-aaaaaaa')
    api.get_resource_update_status
      .mockResolvedValueOnce({ status: 'running', progress: 45 })
      .mockResolvedValue({ status: 'success' })
    api.get_resource_version.mockResolvedValue({ current_version: 'updated' })
    await vi.advanceTimersByTimeAsync(1000)
    expect(view.job.value.progress).toBe(45)
    await vi.advanceTimersByTimeAsync(5000)
    expect(view.info.value.current_version).toBe('updated')
    expect(api.get_resource_version).toHaveBeenLastCalledWith(true)
    expect(view.canInstall.value).toBe(false)
    expect(api.get_resource_update_status).toHaveBeenCalledTimes(3)
  })
  it('shows the checked version and requires another check after version drift', async () => {
    await mount()
    await view.check()
    async function render() {
      const app = createSSRApp({ ...ManagerResourceUpdate, setup: () => view }, props)
      setupCssRenderSsr(app)
      return renderToString(app)
    }
    const checked = await render()
    expect(checked).toContain('v2026.08.23-aaaaaaa')
    expect(checked).toContain('下载并安装')
    expect(checked).not.toContain('自动检查更新')
    await view.install()
    api.get_resource_update_status.mockResolvedValueOnce({
      status: 'error',
      message: '资源版本已变化，请重新检查更新'
    })
    await vi.advanceTimersByTimeAsync(1000)
    const failed = await render()
    expect(failed).toContain('重新检查更新')
    expect(failed).not.toContain('下载并安装')
    await view.install()
    expect(api.start_resource_update).toHaveBeenCalledTimes(1)
  })
  it('invalidates the previous check on network errors and blocks unavailable updates', async () => {
    await mount()
    await view.check()
    api.get_resource_version.mockRejectedValueOnce(new Error('offline'))
    await view.check()
    expect(view.error.value).toBe('offline')
    await view.install()
    api.get_resource_version.mockResolvedValueOnce({ update_available: true, remote_version: '' })
    await view.check()
    await view.install()
    api.get_resource_version.mockResolvedValueOnce({ update_available: false })
    await view.check()
    await view.install()
    expect(api.start_resource_update).not.toHaveBeenCalled()
  })
  it('keeps local selection offline and handles maintenance, cancellation and failure', async () => {
    await mount()
    props.disabled = true
    await view.install(true)
    expect(api.install_local_resource).not.toHaveBeenCalled()
    props.disabled = false
    await view.install(true)
    expect(view.job.value.status).toBe('idle')
    api.install_local_resource.mockResolvedValueOnce({ status: 'running' })
    await view.install(true)
    api.get_resource_update_status.mockResolvedValueOnce({ status: 'error', message: 'bad zip' })
    await vi.advanceTimersByTimeAsync(1000)
    expect(view.job.value.message).toBe('bad zip')
    expect(api.get_resource_version.mock.calls).toEqual([[true], [true]])
    expect(api.start_resource_update).not.toHaveBeenCalled()
  })
  it('rejoins running work, stops on a status error and cancels polling on unmount', async () => {
    api.get_resource_update_status.mockResolvedValue({ status: 'running' })
    await mount()
    api.get_resource_update_status.mockRejectedValueOnce(new Error('disconnected'))
    await vi.advanceTimersByTimeAsync(5000)
    expect(view.error.value).toBe('disconnected')
    expect(api.get_resource_update_status).toHaveBeenCalledTimes(2)
    await view.run(view.refresh)
    hooks.unmounted.forEach((callback) => callback())
    await vi.advanceTimersByTimeAsync(5000)
    expect(api.get_resource_update_status).toHaveBeenCalledTimes(3)
  })
})
