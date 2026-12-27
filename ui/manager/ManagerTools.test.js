import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { readFileSync } from 'node:fs'
import { setup as setupCssRenderSsr } from '@css-render/vue3-ssr'
import { parse } from '@vue/compiler-sfc'
import { renderToString } from 'vue/server-renderer'
import { compile, createSSRApp, effectScope } from 'vue'
import ManagerTools from './ManagerTools.vue'

const hooks = vi.hoisted(() => ({ mounted: [], unmounted: [] }))
vi.mock('vue', async (original) => ({
  ...(await original()),
  useSSRContext: () => ({ modules: new Set() }),
  onMounted: (callback) => hooks.mounted.push(callback),
  onUnmounted: (callback) => hooks.unmounted.push(callback)
}))

describe('manager maintenance tools', () => {
  let scope, component, api, exposed
  beforeEach(async () => {
    vi.useFakeTimers()
    hooks.unmounted = []
    api = {
      get_network_settings: vi.fn(async () => ({ http_proxy: '', github_proxy: '' })),
      save_network_settings: vi.fn(async (values) => values),
      get_maa_installations: vi.fn(async () => ({
        groups: [
          {
            target: '/shared/maa',
            instances: ['one', 'two'],
            channels: ['stable'],
            running: false
          }
        ],
        errors: []
      })),
      get_maintenance_status: vi.fn(async () => ({ status: 'idle' })),
      start_maa_maintenance: vi.fn(async () => ({ ok: true })),
      get_storage_usage: vi.fn(async () => ({
        rows: [{ idx: 0, name: 'one', path: '/one', log: 1024, screenshot: 0 }]
      })),
      clean_instance_storage: vi.fn(async () => ({ ok: true, deleted: 2, freed: 1024, errors: [] }))
    }
    scope = effectScope()
    await mountTools()
  })
  async function mountTools() {
    hooks.mounted = []
    component = scope.run(() =>
      ManagerTools.setup(
        { api },
        {
          expose(value) {
            exposed = value
          }
        }
      )
    )
    await Promise.all(hooks.mounted.map((callback) => callback()))
  }
  afterEach(() => {
    hooks.unmounted.forEach((callback) => callback())
    scope.stop()
    vi.useRealTimers()
  })
  async function renderTools() {
    const app = createSSRApp({ ...ManagerTools, setup: () => component }, { api })
    setupCssRenderSsr(app)
    return renderToString(app)
  }
  function expectNetworkInputs(html, disabled) {
    const inputs = html.match(/<input\b[^>]*>/g)
    expect(inputs).toHaveLength(3)
    for (const input of inputs) expect(/\sdisabled\b/.test(input)).toBe(disabled)
  }
  it('locks network fields after an initial read failure until returning to the tab succeeds', async () => {
    api.get_network_settings.mockClear().mockRejectedValueOnce(new Error('network read failed'))
    await mountTools()
    const failed = await renderTools()
    expect(failed).toContain('network read failed')
    const buttons = failed.match(/<button\b[^>]*>[\s\S]*?<\/button>/g)
    expect(buttons.find((button) => button.includes('重新加载'))).not.toMatch(/ disabled\b/)
    expect(buttons.find((button) => button.includes('保存网络配置'))).toMatch(/ disabled\b/)
    expectNetworkInputs(failed, true)
    component.changeTab('storage')
    await vi.advanceTimersByTimeAsync(0)
    component.changeTab('network')
    await vi.advanceTimersByTimeAsync(0)
    expect(api.get_network_settings).toHaveBeenCalledTimes(2)
    const recovered = await renderTools()
    expect(recovered).not.toContain('network read failed')
    expectNetworkInputs(recovered, false)
    expect(recovered).not.toMatch(/<button\b[^>]* disabled\b/)
  })
  it('keeps proxy edits when returning from another tab until the user reloads', async () => {
    expect(exposed.networkDirty.value).toBe(false)
    component.network.value.github_proxy = 'https://proxy.example/'
    component.changeTab('storage')
    expect(exposed.busy.value).toBe(true)
    await vi.advanceTimersByTimeAsync(0)
    component.changeTab('network')
    expect(exposed.busy.value).toBe(false)
    expect(exposed.networkDirty.value).toBe(true)
    expect(component.network.value.github_proxy).toBe('https://proxy.example/')
    expect(api.get_network_settings).toHaveBeenCalledTimes(1)
    expect(await renderTools()).toContain('放弃修改并重新加载')
    await component.loadNetwork()
    expect(component.network.value.github_proxy).toBe('')
    expect(exposed.networkDirty.value).toBe(false)
  })
  it('keeps an update panel open until its request settles', () => {
    component.changeTab('resource')
    component.updatePanel.value = { busy: true }
    component.changeTab('network')
    expect(exposed.busy.value).toBe(true)
    expect(component.tab.value).toBe('resource')
    component.updatePanel.value.busy = false
    expect(exposed.busy.value).toBe(false)
    component.changeTab('mower')
    expect(component.tab.value).toBe('mower')
  })
  it('shows the selected MAA directory owners and hides the release channel for resource updates', async () => {
    component.changeTab('maa')
    await vi.advanceTimersByTimeAsync(0)
    const core = await renderTools()
    expect(core).toContain('one、two')
    expect(core).toContain('正式版')
    expect(core).toContain('本次更新通道')
    component.component.value = 'resource'
    expect(await renderTools()).not.toContain('本次更新通道')
  })
  it('saves proxy edits against their opening snapshot and reports failure without claiming success', async () => {
    component.network.value.http_proxy = 'http://127.0.0.1:7890'
    await component.saveNetwork()
    expect(api.save_network_settings).toHaveBeenCalledWith(
      { http_proxy: 'http://127.0.0.1:7890', github_proxy: '' },
      { http_proxy: '', github_proxy: '' }
    )
    api.save_network_settings.mockRejectedValue(new Error('changed'))
    await component.saveNetwork()
    expect(component.error.value).toBe('changed')
    expect(component.notice.value).toBe('')
  })
  it('disables all network inputs while saving so a response cannot discard an edit', async () => {
    let finishSave
    api.save_network_settings.mockReturnValueOnce(
      new Promise((resolve) => {
        finishSave = resolve
      })
    )
    component.network.value.github_token = 'synthetic_token'
    const saving = component.saveNetwork()
    try {
      expectNetworkInputs(await renderTools(), true)
    } finally {
      finishSave({ ...component.network.value })
      await saving
    }
    expectNetworkInputs(await renderTools(), false)
    expect(component.network.value.github_token).toBe('synthetic_token')
  })
  it('keeps the current tab during a network read and loads MAA after the read finishes', async () => {
    let finishRead
    api.get_network_settings.mockReturnValueOnce(
      new Promise((resolve) => {
        finishRead = resolve
      })
    )
    const reading = component.loadNetwork()
    await Promise.resolve()
    component.changeTab('maa')
    expect(component.tab.value).toBe('network')
    expect(api.get_maa_installations).not.toHaveBeenCalled()

    finishRead({ http_proxy: 'http://saved-proxy:7890', github_proxy: '' })
    await reading
    component.changeTab('maa')
    await vi.advanceTimersByTimeAsync(0)
    expect(component.tab.value).toBe('maa')
    expect(component.groups.value.map(({ target }) => target)).toEqual(['/shared/maa'])
    expect(component.busy.value).toBe(false)
  })
  it('keeps the network draft during saving and loads storage after saving finishes', async () => {
    let finishSave
    api.save_network_settings.mockReturnValueOnce(
      new Promise((resolve) => {
        finishSave = resolve
      })
    )
    component.network.value.http_proxy = 'http://saved-proxy:7890'
    const saving = component.saveNetwork()
    await Promise.resolve()
    component.changeTab('storage')
    expect(component.tab.value).toBe('network')
    expect(component.network.value.http_proxy).toBe('http://saved-proxy:7890')
    expect(api.get_storage_usage).not.toHaveBeenCalled()

    finishSave({ http_proxy: 'http://saved-proxy:7890', github_proxy: '' })
    await saving
    component.network.value.http_proxy = 'http://next-proxy:7890'
    await vi.advanceTimersByTimeAsync(0)
    expect(component.network.value.http_proxy).toBe('http://next-proxy:7890')
    expect(api.get_storage_usage).not.toHaveBeenCalled()
    component.changeTab('storage')
    await vi.advanceTimersByTimeAsync(0)
    expect(component.tab.value).toBe('storage')
    expect(component.storage.value.map(({ name }) => name)).toEqual(['one'])
    expect(component.busy.value).toBe(false)
  })
  it('requires a matching successful check for the selected directory and component', async () => {
    await component.loadMaa()
    component.job.value = {
      status: 'completed',
      action: 'check',
      target: '/shared/maa',
      channel: 'stable',
      component: 'core',
      result: { available: true }
    }
    expect(component.canUpdate.value).toBe(true)
    component.channel.value = 'beta'
    expect(component.canUpdate.value).toBe(false)
    component.channel.value = 'stable'
    component.groups.value[0].running = true
    expect(component.canUpdate.value).toBe(false)
  })
  it.each([false, undefined])(
    'keeps manager maintenance buttons available regardless of instance update choice %s',
    async (legacyChoice) => {
      await component.loadMaa()
      component.groups.value[0].updates_enabled = legacyChoice
      const { descriptor } = parse(
        readFileSync(new URL('./ManagerTools.vue', import.meta.url), 'utf8')
      )
      const actions = descriptor.template.content
        .match(/<div class="actions">[\s\S]+?<\/div>/g)
        .find((section) => section.includes("maintenance('check')"))
      async function renderActions() {
        const controls = []
        const app = createSSRApp({
          setup: () => ({ ...component }),
          render: compile(actions),
          components: {
            NButton: {
              emits: ['click'],
              setup(_props, { attrs, emit }) {
                controls.push({ disabled: attrs.disabled, emit })
                return () => null
              }
            }
          }
        })
        await renderToString(app)
        return controls
      }
      const [, check, unavailableUpdate] = await renderActions()
      expect(check.disabled).toBe(false)
      expect(unavailableUpdate.disabled).toBe(true)
      check.emit('click')
      await vi.waitFor(() =>
        expect(api.start_maa_maintenance).toHaveBeenCalledWith(
          '/shared/maa',
          'stable',
          'core',
          'check'
        )
      )
      await vi.waitFor(() => expect(component.busy.value).toBe(false))
      component.job.value = {
        status: 'completed',
        action: 'check',
        target: '/shared/maa',
        channel: 'stable',
        component: 'core',
        result: { available: true }
      }
      const [, , update] = await renderActions()
      expect(update.disabled).toBe(false)
      update.emit('click')
      await vi.waitFor(() =>
        expect(api.start_maa_maintenance).toHaveBeenCalledWith(
          '/shared/maa',
          'stable',
          'core',
          'update'
        )
      )
    }
  )
  it('checks and installs MAA resources separately from the core in the selected directory', async () => {
    await component.loadMaa()
    component.component.value = 'resource'
    const checked = {
      status: 'completed',
      action: 'check',
      target: '/shared/maa',
      channel: 'stable',
      component: 'resource',
      result: { available: true }
    }
    api.get_maintenance_status.mockResolvedValueOnce(checked)
    await component.maintenance('check')
    expect(api.start_maa_maintenance).toHaveBeenCalledWith(
      '/shared/maa',
      'stable',
      'resource',
      'check'
    )
    expect(component.canUpdate.value).toBe(true)
    component.component.value = 'core'
    expect(component.canUpdate.value).toBe(false)
    component.component.value = 'resource'
    await component.maintenance('update')
    expect(api.start_maa_maintenance).toHaveBeenLastCalledWith(
      '/shared/maa',
      'stable',
      'resource',
      'update'
    )
  })
  it('polls only an active maintenance job and stops polling on completion', async () => {
    await component.loadMaa()
    api.get_maintenance_status
      .mockResolvedValueOnce({ status: 'running' })
      .mockResolvedValue({ status: 'completed', message: 'done' })
    await component.maintenance('check')
    expect(api.start_maa_maintenance).toHaveBeenCalledWith('/shared/maa', 'stable', 'core', 'check')
    await vi.advanceTimersByTimeAsync(1000)
    const count = api.get_maintenance_status.mock.calls.length
    await vi.advanceTimersByTimeAsync(5000)
    expect(api.get_maintenance_status).toHaveBeenCalledTimes(count)
    expect(component.job.value.status).toBe('completed')
  })
  it('does not poll after unmount', async () => {
    api.get_maintenance_status.mockResolvedValue({ status: 'running' })
    await component.loadMaa()
    hooks.unmounted.forEach((callback) => callback())
    const count = api.get_maintenance_status.mock.calls.length
    await vi.advanceTimersByTimeAsync(5000)
    expect(api.get_maintenance_status).toHaveBeenCalledTimes(count)
  })
  it('cleans the captured row and explicit categories only after confirmation', async () => {
    await component.loadStorage()
    expect(api.clean_instance_storage).not.toHaveBeenCalled()
    component.cleanup.value = component.storage.value[0]
    component.days.value = 14
    component.categories.value = ['log']
    await component.clean()
    expect(api.clean_instance_storage).toHaveBeenCalledWith(
      0,
      { name: 'one', path: '/one' },
      ['log'],
      14
    )
    expect(component.notice.value).toContain('2 个文件')
    expect(component.cleanup.value).toBeNull()
  })
  it('shows partial cleanup errors together with the actual deleted count', async () => {
    await component.loadStorage()
    component.cleanup.value = component.storage.value[0]
    api.clean_instance_storage.mockResolvedValue({
      ok: true,
      deleted: 1,
      freed: 100,
      errors: ['permission denied']
    })
    await component.clean()
    expect(component.notice.value).toContain('1 个文件')
    expect(component.notice.value).toContain('permission denied')
  })
})
