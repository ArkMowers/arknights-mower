import { readFileSync } from 'node:fs'
import { parse } from '@vue/compiler-sfc'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  compile,
  createApp,
  createRenderer,
  createSSRApp,
  defineComponent,
  effectScope,
  h,
  nextTick,
  provide,
  reactive,
  ref
} from 'vue'
import { renderToString } from 'vue/server-renderer'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import App from './App.vue'
import { mowerDarkCssVariables, mowerLightCssVariables } from '@/theme/mower'
import { failBoot, releaseBoot } from '@/boot/bootScreen'
import { configProfilesKey } from '@/composables/configProfiles'
import { themeSelectionKey } from '@/composables/themeSelection'
import { logViewMenuKey } from '@/stores/logWorkspace'
import { windowMinimizedKey } from '@/window-shell/context.js'
import { routes } from './routes'

const state = vi.hoisted(() => ({
  mounted: [],
  unmounted: [],
  client: {
    get: vi.fn(),
    post: vi.fn(),
    patch: vi.fn(),
    defaults: { headers: { common: {} } },
    interceptors: { response: { use: vi.fn(), eject: vi.fn() } }
  },
  responseRejected: null,
  config: null,
  mower: null,
  plan: null,
  rescuePlan: null,
  resource: null,
  gui: null,
  loaded: null,
  loadUpdateNotice: vi.fn(),
  updateNotice: null,
  ackUpdateNotice: vi.fn(),
  loadWatermark: vi.fn(async () => 'mower'),
  closeWindow: vi.fn(),
  route: null,
  router: null,
  shellMetadata: null,
  shellActive: false,
  shellConnected: null,
  shellState: null,
  sidebarInitialize: vi.fn(async () => true),
  sidebarFlush: vi.fn(async () => {}),
  navigated: []
}))
vi.mock('./router.js', () => ({
  get default() {
    return state.router
  }
}))
vi.mock('@/boot/bootScreen', async (original) => {
  const boot = await original()
  return { ...boot, failBoot: vi.fn(boot.failBoot), releaseBoot: vi.fn(boot.releaseBoot) }
})
vi.mock('axios', () => ({ default: state.client }))
vi.mock('vue', async (original) => ({
  ...(await original()),
  createApp: vi.fn(),
  useSSRContext: () => ({ modules: new Set() }),
  inject: (key) => (key === 'axios' ? state.client : state.loaded),
  provide: vi.fn(),
  onMounted: (callback) => state.mounted.push(callback),
  onBeforeUnmount: (callback) => state.unmounted.push(callback)
}))
vi.mock('pinia', async (original) => {
  const { toRef } = await import('vue')
  return {
    ...(await original()),
    storeToRefs: (store) =>
      Object.fromEntries(Object.keys(store).map((key) => [key, toRef(store, key)]))
  }
})
vi.mock('vue-router', async (original) => ({
  ...(await original()),
  useRoute: () => state.route,
  useRouter: () => state.router
}))
vi.mock('@/stores/config', () => ({ useConfigStore: () => state.config }))
vi.mock('@/stores/mower', () => ({ useMowerStore: () => state.mower }))
vi.mock('@/stores/plan', () => ({
  usePlanStore: () => state.plan,
  useRescuePlanStore: () => state.rescuePlan
}))
vi.mock('@/stores/resourceVersion', () => ({ useResourceVersionStore: () => state.resource }))
vi.mock('@/stores/gui', () => ({ useGuiStore: () => state.gui }))
vi.mock('@/stores/updateNotice', () => ({
  useUpdateNoticeStore: () => ({
    notice: state.updateNotice,
    loadUpdateNotice: state.loadUpdateNotice,
    ackUpdateNotice: state.ackUpdateNotice
  })
}))
vi.mock('@/stores/watermark', () => ({
  usewatermarkStore: () => ({
    getwatermarkinfo: state.loadWatermark
  })
}))
vi.mock('@/composables/sidebarPreferences', () => ({
  useSidebarPreferences: () => ({
    initialize: state.sidebarInitialize,
    flush: state.sidebarFlush,
    initialized: { value: true },
    persistenceError: { value: false }
  })
}))
vi.mock('@/components/SidebarEditor.vue', () => ({
  default: defineComponent({
    props: ['show'],
    setup: (props) => () => (props.show ? h('section', { 'data-sidebar-editor': true }) : null)
  })
}))
vi.mock('@/window-shell/adapter.js', () => ({
  createWindowShellAdapter: () => ({
    close: state.closeWindow,
    metadata: state.shellMetadata,
    active: ref(state.shellActive),
    connected: state.shellConnected,
    platform: ref('windows'),
    capabilities: ref({ enabled: true, move: 'bridge', resize: 'native' }),
    state: state.shellState,
    initialize: vi.fn(),
    dispose: vi.fn()
  }),
  formatWindowTitle: vi.fn(),
  formatEmulatorLabel: vi.fn()
}))
vi.mock('@/utils/modal-drag.js', () => ({ installModalDragging: () => vi.fn() }))
vi.mock('@/components/Feedback.vue', () => ({ default: {} }))
vi.mock('@/components/GlobalUpdateDrop.vue', () => ({ default: {} }))
vi.mock('@/components/WindowTitlebar.vue', () => ({
  default: defineComponent({
    props: ['theme'],
    setup: (props) => () =>
      h('header', {
        'data-window-theme': props.theme
      })
  })
}))
vi.mock('@/components/AppMenuBar.vue', () => ({
  default: defineComponent({
    props: {
      mode: String,
      active: { type: Boolean, default: true }
    },
    setup: (props) => () =>
      h('nav', {
        'data-app-menus': true,
        'data-menu-mode': props.mode,
        'data-menu-active': String(props.active)
      })
  })
}))
vi.mock('@/components/HelpDialog.vue', () => ({ default: { render: () => null } }))
vi.mock('@/components/ConfigProfilesController.vue', () => ({ default: { render: () => null } }))
vi.mock('@/components/AppSidebar.vue', () => ({
  default: defineComponent(() => () => h('nav', { 'data-sidebar': 'main' }))
}))
vi.mock('@/components/MobileTabBar.vue', () => ({ default: { render: () => null } }))
vi.mock('@/components/CrashRecoveryNotice.vue', () => ({ default: { render: () => null } }))
vi.mock('naive-ui', async (original) => {
  const wrapper = defineComponent({
    setup:
      (_, { slots }) =>
      () =>
        h('div', slots.default?.())
  })
  const overlay = defineComponent({
    props: ['show'],
    setup:
      (props, { slots }) =>
      () =>
        props.show ? h('aside', slots.default?.()) : null
  })
  return {
    ...(await original()),
    useDialog: () => ({ warning: vi.fn() }),
    useMessage: () => ({ loading: vi.fn(), success: vi.fn(), info: vi.fn(), error: vi.fn() }),
    useNotification: () => ({ create: vi.fn(() => ({ destroy: vi.fn() })) }),
    ...Object.fromEntries(
      [
        'NConfigProvider',
        'NNotificationProvider',
        'NDialogProvider',
        'NMessageProvider',
        'NLoadingBarProvider',
        'NLayout',
        'NLayoutContent',
        'NLayoutFooter'
      ].map((name) => [name, wrapper])
    ),
    NConfigProvider: defineComponent({
      props: ['theme'],
      setup:
        (props, { slots }) =>
        () =>
          h('div', { 'data-page-theme': props.theme ? 'dark' : 'light' }, slots.default?.())
    }),
    NLayoutSider: defineComponent({
      props: ['width', 'collapsed'],
      setup:
        (props, { slots }) =>
        () =>
          h(
            'aside',
            { 'data-width': props.width, 'data-collapsed': String(props.collapsed) },
            slots.default?.()
          )
    }),
    NModal: overlay,
    NDrawer: overlay,
    NTooltip: defineComponent({
      inheritAttrs: false,
      setup:
        (_, { slots }) =>
        () =>
          slots.trigger?.()
    }),
    NGlobalStyle: { render: () => null },
    NWatermark: { render: () => null }
  }
})

function deferred() {
  let resolve
  let reject
  const promise = new Promise((resolvePromise, rejectPromise) => {
    resolve = resolvePromise
    reject = rejectPromise
  })
  return { promise, resolve, reject }
}

describe('desktop page startup', () => {
  let scope
  let component
  beforeEach(() => {
    vi.clearAllMocks()
    state.mounted = []
    state.unmounted = []
    state.loaded = ref(false)
    state.loadUpdateNotice.mockResolvedValue({ should_show: false })
    state.loadWatermark.mockResolvedValue('mower')
    state.client.get.mockReset()
    state.client.patch.mockReset().mockResolvedValue({ data: {} })
    state.shellMetadata = { version: '' }
    state.shellActive = false
    state.shellConnected = ref(false)
    state.shellState = ref({ maximized: false, minimized: false })
    state.route = reactive({ meta: {} })
    state.navigated = []
    state.router = {
      push: vi.fn(async () => {}),
      resolve: vi.fn((path) => ({
        path,
        fullPath: path,
        meta: {},
        matched: [{ components: { default: { render: () => null } } }]
      })),
      afterEach: (callback) => {
        state.navigated.push(callback)
        return () => state.navigated.splice(state.navigated.indexOf(callback), 1)
      }
    }
    state.updateNotice = reactive({ changelog: '', current_version: '4.1.6-alpha.15' })
    state.ackUpdateNotice.mockReset().mockResolvedValue()
    state.client.post.mockResolvedValue({ data: {} })
    state.responseRejected = null
    state.client.interceptors.response.use.mockImplementation((_success, failure) => {
      state.responseRejected = failure
      return 17
    })
    state.client.get.mockResolvedValue({
      data: {
        ok: true,
        active_id: 'default',
        generation: '0',
        profiles: [{ id: 'default', name: '默认配置' }],
        groups: [],
        busy: false
      }
    })
    state.client.defaults.headers.common = {}
    state.config = reactive({
      start_automatically: true,
      resource_update_enable: true,
      resource_update_auto_update: true,
      theme: 'light',
      webview: { scale: 1 },
      simulator: {},
      manager_owned_device: false,
      adb: '',
      load_config: vi.fn(async () => {}),
      load_shop: vi.fn(async () => {}),
      load_item: vi.fn(async () => {}),
      bind_plan_store: vi.fn()
    })
    state.plan = reactive({
      operators: [],
      load_plan: vi.fn(async () => {}),
      load_operators: vi.fn(async () => {})
    })
    state.rescuePlan = reactive({
      autosave_paused: false,
      wait_for_plan_save: vi.fn(async () => {})
    })
    state.mower = reactive({
      ws: null,
      running: false,
      log_lines: ['existing log'],
      auto_start_handled: false,
      desktop_startup_handled: false,
      updates_enabled: true,
      deployment: null,
      listen_ws: vi.fn(),
      clear_legacy_logs: vi.fn(),
      get_running: vi.fn(async () => {
        state.mower.auto_start_handled = true
        state.mower.desktop_startup_handled = true
      })
    })
    state.resource = reactive({
      info: {},
      loadResourceJob: vi.fn(async () => false),
      loadResourceVersionLocal: vi.fn(async () => {}),
      loadResourceVersion: vi.fn(async () => ({ update_available: true })),
      installResource: vi.fn(async () => true)
    })
    state.gui = reactive({
      softwareVersionDisplay: 'version',
      watermarkVisible: true,
      halloweenMode: 'off',
      christmasMode: 'off',
      loaded: true,
      loading: false,
      saving: false,
      error: '',
      displayDisabled: false,
      load: vi.fn(async () => true),
      setSoftwareVersionDisplay: vi.fn(async (value) => {
        state.gui.softwareVersionDisplay = value
        return true
      }),
      retry: vi.fn(async () => true)
    })
    vi.stubGlobal('window', {
      innerWidth: 1000,
      location: { search: '', port: '58100' },
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      scrollTo: vi.fn()
    })
    const rootClasses = new Set()
    vi.stubGlobal('document', {
      hidden: false,
      location: { search: '' },
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      getAnimations: vi.fn(() => []),
      documentElement: {
        clientWidth: 1000,
        dataset: {},
        classList: {
          add: vi.fn((token) => rootClasses.add(token)),
          remove: vi.fn((token) => rootClasses.delete(token)),
          contains: (token) => rootClasses.has(token)
        },
        style: { setProperty: vi.fn(), removeProperty: vi.fn() }
      }
    })
    vi.stubGlobal('sessionStorage', { getItem: vi.fn(() => null), removeItem: vi.fn() })
  })
  afterEach(() => {
    unmount()
    state.config.$dispose?.()
    state.plan.$dispose?.()
    vi.unstubAllGlobals()
  })
  function unmount() {
    state.unmounted.forEach((callback) => callback())
    state.unmounted = []
    scope?.stop()
  }
  async function mount(props = {}) {
    state.mounted = []
    scope = effectScope()
    component = scope.run(() => App.setup(props, { expose: () => {} }))
    for (const callback of state.mounted) await callback()
    return component
  }

  it('shares the title-bar profile controller with settings actions', async () => {
    const component = await mount()
    expect(provide).toHaveBeenCalledWith(configProfilesKey, component.configProfiles)
  })

  it('dispatches View commands to the mounted log controls and applies the shared scale', async () => {
    state.route.name = 'log'
    const component = await mount()
    const [, logMenu] = provide.mock.calls.find(([key]) => key === logViewMenuKey)
    const toggle = vi.fn()
    logMenu.value = {
      options: ref([{ key: 'log-view-screenshot-toggle', checked: true }]),
      toggle
    }
    expect(component.logViewOptions.value).toEqual(logMenu.value.options.value)
    component.handleViewAction('log-view-screenshot-toggle')
    expect(toggle).toHaveBeenCalledExactlyOnceWith('log-view-screenshot-toggle')
    state.route.name = 'settings'
    expect(component.logViewOptions.value).toEqual([])
    state.route.name = 'log'
    logMenu.value = null
    expect(component.logViewOptions.value).toEqual([])

    state.loaded.value = true
    component.handleViewAction('zoom-in')
    await nextTick()
    expect(state.config.webview.scale).toBe(1.25)
    expect(document.documentElement.style.zoom).toBe(1.25)
    component.handleViewAction('actual-size')
    await nextTick()
    expect(document.documentElement.style.zoom).toBe(1)
  })

  it('provides the native minimized state to page components', async () => {
    await mount()
    const minimized = provide.mock.calls.find(([key]) => key === windowMinimizedKey)[1]
    expect(minimized.value).toBe(false)
    state.shellState.value = { maximized: false, minimized: true }
    expect(minimized.value).toBe(true)
    state.shellState.value = { maximized: true, minimized: false }
    expect(minimized.value).toBe(false)
  })

  it.each([
    [false, true, '浏览器实例'],
    [true, false, '桌面实例']
  ])(
    'uses the authenticated instance name with shell requested=%s and manager owned=%s',
    async (shellRequested, managerOwned, instanceName) => {
      window.location.search = '?token=valid-session&instance_name=伪造名称'
      document.location.search = window.location.search
      state.shellMetadata.requested = shellRequested
      state.config.manager_owned_device = managerOwned
      state.client.get.mockImplementation(async (url) => {
        if (url.endsWith('/process-control/info')) {
          return { data: { ok: true, supported: true, name: instanceName } }
        }
        return {
          data: {
            ok: true,
            active_id: 'default',
            generation: '0',
            profiles: [{ id: 'default', name: '默认配置' }],
            groups: [],
            busy: false
          }
        }
      })

      await mount()

      expect(state.client.get).toHaveBeenCalledWith('/process-control/info')
      expect(state.client.defaults.headers.common.token).toBe('valid-session')
      await vi.waitFor(() => expect(document.title).toBe(`${instanceName} - arknights-mower`))
    }
  )

  it('keeps the ordinary browser title when the instance info token is rejected', async () => {
    window.location.search = '?token=invalid-session'
    document.location.search = window.location.search
    state.config.manager_owned_device = true
    state.client.get.mockImplementation(async (url) => {
      if (url.endsWith('/process-control/info')) {
        const error = new Error('unauthorized')
        error.response = { status: 403 }
        throw error
      }
      return {
        data: {
          ok: true,
          active_id: 'default',
          generation: '0',
          profiles: [{ id: 'default', name: '默认配置' }],
          groups: [],
          busy: false
        }
      }
    })

    await mount()

    expect(document.title).toBe('arknights-mower')
  })

  it('does not request manager title information for a standalone instance', async () => {
    window.location.search = '?token=valid-session'
    document.location.search = '?token=valid-session'

    await mount()

    expect(state.client.get).not.toHaveBeenCalledWith('/process-control/info')
  })

  it('does not request instance title information without an authenticated session', async () => {
    state.shellMetadata.requested = true

    await mount()

    expect(state.client.get).not.toHaveBeenCalledWith('/process-control/info')
  })

  it('shares theme selection with settings while retaining direct configuration updates', async () => {
    const component = await mount()
    expect(provide).toHaveBeenCalledWith(themeSelectionKey, component.setTheme)
    component.setTheme('dark')
    await nextTick()
    expect(state.config.theme).toBe('dark')
    expect(document.documentElement.dataset.mowerTheme).toBe('dark')
  })

  it('closes a managed window directly without saving or applying a standalone exit choice', async () => {
    const savePreference = vi.fn()
    window.pywebview = {
      api: {
        get_close_preference: vi.fn(async () => ({
          managed: true,
          tray_enabled: false,
          choice: 'exit',
          remember: true
        })),
        set_close_preference: savePreference
      }
    }
    state.closeWindow.mockResolvedValue(true)
    await mount()
    state.client.post.mockClear()
    await expect(component.handleWindowControl('close')).resolves.toBe(true)
    expect(state.closeWindow).toHaveBeenCalledOnce()
    expect(component.closeModal.value).toBe(false)
    expect(savePreference).not.toHaveBeenCalled()
    expect(state.client.post).not.toHaveBeenCalled()
  })

  // 侧栏版本按钮的可见文字：版本号、类型名和资源版本名排版时拆成多段，文字整体保持完整。
  function badgeText(html, className) {
    const button = new RegExp(`<button\\b[^>]*class="${className}[ "][^>]*>([\\s\\S]*?)</button>`)
    return button.exec(html)?.[1].replace(/<[^>]+>/g, '')
  }

  async function renderShell(component) {
    const app = createSSRApp({ ...App, setup: () => component })
    app.use(createPinia())
    app.config.globalProperties.$route = state.route
    app.component(
      'router-view',
      defineComponent({
        props: ['route'],
        setup: (props) => () => h('main', { 'data-content-route': props.route?.fullPath })
      })
    )
    const context = {}
    let html = await renderToString(app, context)
    for (const [target, content] of Object.entries(context.teleports || {})) {
      const host = new RegExp(`(<div id="${target.slice(1)}"[^>]*>)`)
      html = html.replace(host, (opening) => opening + content)
    }
    return html
  }

  it('shares assistant visibility with the mounted business page', async () => {
    const component = await mount()
    const visibility = provide.mock.calls.find(([key]) => key === 'chat_panel_visible')?.[1]
    expect(visibility).toBe(component.showChatBot)
    component.openChatBot()
    expect(visibility.value).toBe(true)
    component.showChatBot.value = false
    expect(visibility.value).toBe(false)
  })

  function mountLayout(component) {
    const { descriptor } = parse(readFileSync(new URL('./App.vue', import.meta.url), 'utf8'))
    const findLayout = (node) =>
      node.tag === 'n-layout' ? node : node.children?.map(findLayout).find(Boolean)
    const layout = findLayout(descriptor.template.ast)
    expect(layout).toBeTruthy()
    const node = (tag, text = '') => ({
      tag,
      text,
      props: {},
      style: {},
      children: [],
      parent: null,
      insertions: 0
    })
    const renderer = createRenderer({
      createElement: (tag) => node(tag),
      createText: (text) => node('#text', text),
      createComment: (text) => node('#comment', text),
      setText: (target, text) => (target.text = text),
      setElementText: (target, text) => (target.text = text),
      parentNode: (target) => target.parent,
      nextSibling: (target) => target.parent?.children[target.parent.children.indexOf(target) + 1],
      patchProp: (target, key, _previous, value) => (target.props[key] = value),
      insert(target, parent, anchor = null) {
        target.insertions++
        if (target.parent) target.parent.children.splice(target.parent.children.indexOf(target), 1)
        target.parent = parent
        const index = anchor ? parent.children.indexOf(anchor) : -1
        parent.children.splice(index < 0 ? parent.children.length : index, 0, target)
      },
      remove(target) {
        target.parent.children.splice(target.parent.children.indexOf(target), 1)
        target.parent = null
      }
    })
    const app = renderer.createApp({
      setup: () => ({ ...component }),
      render: compile(layout.loc.source, { comments: false }),
      components: {
        NLayout: defineComponent(
          (_, { slots }) =>
            () =>
              h('div', slots.default?.())
        ),
        NLayoutSider: defineComponent(() => () => h('aside')),
        NLayoutFooter: defineComponent(
          (_, { slots }) =>
            () =>
              h('footer', slots.default?.())
        ),
        MobileTabBar: defineComponent(() => () => h('nav', { 'data-mobile-tabs': true })),
        NLayoutContent: defineComponent(
          (_, { slots }) =>
            () =>
              h('div', slots.default?.())
        ),
        NWatermark: defineComponent({
          props: ['content'],
          setup: (props) => () => h('div', { 'data-version-watermark': props.content })
        }),
        RouterView: defineComponent(() => () => h('main', { 'data-current-page': true })),
        ...Object.fromEntries(
          [
            'AppSidebar',
            'SidebarUpdateChecks',
            'NAlert',
            'FormLoadNotice',
            'ConfigSaveNotice',
            'CrashRecoveryNotice',
            'ChatBot',
            'Feedback',
            'GlobalUpdateDrop',
            'NModal',
            'NButton'
          ].map((name) => [name, { render: () => null }])
        )
      }
    })
    const root = node('root')
    const all = (target = root) => [target, ...target.children.flatMap(all)]
    const watermark = () => all().find((target) => target.props['data-version-watermark'])
    const page = () => all().find((target) => target.props['data-current-page'])
    const content = () => all().find((node) => node.props.class === 'layout-content-container')
    app.mount(root)
    const mobileTabs = () => all().filter((node) => node.props['data-mobile-tabs'])
    return { app, content, watermark, page, mobileTabs }
  }

  it('keeps the content node in place when switching between the sidebar and mobile tabs', async () => {
    const component = await mount()
    const { app, content, mobileTabs } = mountLayout(component)
    try {
      const main = content()
      expect(main).toBeTruthy()
      expect(mobileTabs()).toHaveLength(0)
      for (const mobile of [true, false]) {
        component.isMobileNav.value = mobile
        await nextTick()
        expect(content()).toBe(main)
        // Moving the same DOM node also resets the scroll position of its descendants.
        expect(main.insertions).toBe(1)
        expect(mobileTabs()).toHaveLength(mobile ? 1 : 0)
      }
    } finally {
      app.unmount()
    }
  })

  it('toggles the mounted content watermark without reloading its version or application data', async () => {
    state.loadWatermark.mockResolvedValue('4.1.6-alpha.42')
    const component = await mount()
    const requests = state.client.get.mock.calls.length
    window.location.reload = vi.fn()
    const { app, page, watermark } = mountLayout(component)
    try {
      const currentPage = page()
      expect(currentPage).toBeTruthy()
      expect(watermark()?.props['data-version-watermark']).toBe('4.1.6-alpha.42')

      state.gui.watermarkVisible = false
      await nextTick()
      expect(watermark()).toBeUndefined()
      expect(page()).toBe(currentPage)

      state.gui.watermarkVisible = true
      await nextTick()
      expect(watermark()?.props['data-version-watermark']).toBe('4.1.6-alpha.42')
      expect(page()).toBe(currentPage)
      expect(state.gui.load).toHaveBeenCalledOnce()
      expect(state.config.load_config).toHaveBeenCalledOnce()
      expect(state.loadWatermark).toHaveBeenCalledOnce()
      expect(state.client.get).toHaveBeenCalledTimes(requests)
      expect(window.location.reload).not.toHaveBeenCalled()
    } finally {
      app.unmount()
    }
  })

  async function useSettingsRouter(initial, logComponent = { render: () => null }) {
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/', name: 'log', component: logComponent },
        { path: '/record/depot', component: { render: () => null } },
        { path: '/mowersettings', component: { render: () => null } }
      ]
    })
    if (initial) await router.push(initial)
    state.router = router
    state.route = reactive({
      get name() {
        return router.currentRoute.value.name
      },
      get meta() {
        return router.currentRoute.value.meta
      },
      get fullPath() {
        return router.currentRoute.value.fullPath
      }
    })
    return router
  }

  it.each(['/record/depot', '/mowersettings'])(
    'refreshes an open log subscription when returning from %s',
    async (otherPage) => {
      const router = await useSettingsRouter('/')
      await mount()
      const reconnect = vi.fn()
      state.mower.ws = { readyState: WebSocket.OPEN, reconnect }

      await router.push('/#task-queue')
      await router.push(otherPage)
      expect(reconnect).not.toHaveBeenCalled()

      await router.push('/')
      expect(reconnect).toHaveBeenCalledOnce()
      expect(state.mower.listen_ws).toHaveBeenCalledOnce()

      state.mower.ws.readyState = WebSocket.CONNECTING
      await router.push(otherPage)
      await router.push('/')
      expect(reconnect).toHaveBeenCalledOnce()
    }
  )

  it('refreshes the log subscription when the document becomes visible again', async () => {
    const router = await useSettingsRouter('/')
    const events = new EventTarget()
    document.addEventListener = events.addEventListener.bind(events)
    document.removeEventListener = events.removeEventListener.bind(events)
    const setHidden = (hidden) => {
      document.hidden = hidden
      events.dispatchEvent(new Event('visibilitychange'))
    }
    await mount()
    const reconnect = vi.fn(() => {
      state.mower.ws.readyState = WebSocket.CONNECTING
    })
    state.mower.ws = { readyState: WebSocket.OPEN, reconnect }

    setHidden(true)
    expect(reconnect).not.toHaveBeenCalled()
    setHidden(false)
    expect(reconnect).toHaveBeenCalledOnce()

    setHidden(true)
    setHidden(false)
    expect(reconnect).toHaveBeenCalledOnce()

    state.mower.ws.readyState = WebSocket.OPEN
    await router.push('/record/depot')
    setHidden(true)
    setHidden(false)
    expect(reconnect).toHaveBeenCalledOnce()

    setHidden(true)
    await router.push('/')
    expect(reconnect).toHaveBeenCalledOnce()
    setHidden(false)
    expect(reconnect).toHaveBeenCalledTimes(2)

    state.mower.ws.readyState = WebSocket.OPEN
    unmount()
    setHidden(true)
    setHidden(false)
    expect(reconnect).toHaveBeenCalledTimes(2)
  })

  it('installs the configuration generation before loading stores and page data', async () => {
    state.config.load_config.mockImplementation(async () => {
      expect(state.client.defaults.headers.common['X-Mower-Config-Generation']).toBe('0')
      expect(state.client.get.mock.calls[0][0]).toContain('/config-profiles')
    })
    await mount()
    expect(state.config.load_config).toHaveBeenCalledOnce()
    expect(state.loaded.value).toBe(true)
  })

  it.each([false, true])(
    'changes settings, page and titlebar together without colour transitions (reduced motion %s)',
    async (reducedMotion) => {
      state.route.meta = { configurationPage: 'settings' }
      window.matchMedia = vi.fn(() => ({ matches: reducedMotion }))
      const component = await mount()
      const root = document.documentElement
      const flushStyles = vi.fn(() => 1000)
      Object.defineProperty(root, 'offsetWidth', { get: flushStyles })

      state.config.theme = 'dark'
      expect(root.classList.add).toHaveBeenCalledWith('mower-theme-changing')
      expect(root.dataset.mowerTheme).toBe('dark')

      await nextTick()
      const html = await renderShell(component)
      expect(html).toContain('data-page-theme="dark"')
      expect(html).toContain('data-window-theme="dark"')
      expect(flushStyles).toHaveBeenCalledOnce()
      expect(root.classList.remove).toHaveBeenCalledWith('mower-theme-changing')
      expect(flushStyles.mock.invocationCallOrder[0]).toBeLessThan(
        root.classList.remove.mock.invocationCallOrder[0]
      )
    }
  )

  it('follows the system in the page, menus and titlebar while retaining the system preference', async () => {
    let changed
    const media = {
      matches: true,
      addEventListener: vi.fn((_event, listener) => {
        changed = listener
      }),
      removeEventListener: vi.fn()
    }
    window.matchMedia = vi.fn((query) =>
      query === '(prefers-color-scheme: dark)' ? media : { matches: false }
    )
    state.config.theme = 'system'
    const component = await mount()
    expect(document.documentElement.dataset.mowerTheme).toBe('dark')
    let html = await renderShell(component)
    expect(html).toContain('data-page-theme="dark"')
    expect(html).toContain('data-window-theme="dark"')
    expect(component.appMenuProps.value.theme).toBe('dark')
    changed({ matches: false })
    await nextTick()
    html = await renderShell(component)
    expect(html).toContain('data-page-theme="light"')
    expect(html).toContain('data-window-theme="light"')
    expect(document.documentElement.dataset.mowerTheme).toBe('light')
    expect(state.config.theme).toBe('system')
    state.config.theme = 'dark'
    await nextTick()
    changed({ matches: false })
    expect(component.theme.value).toBe('dark')
    expect(state.config.theme).toBe('dark')
    state.config.theme = 'system'
    await nextTick()
    expect(component.theme.value).toBe('light')
    expect(state.config.theme).toBe('system')
    unmount()
    expect(media.removeEventListener).toHaveBeenCalledWith('change', changed)
  })

  it('keeps teleported content on the page palette and releases the root variables', async () => {
    await mount()
    const { style } = document.documentElement
    expect(style.setProperty).toHaveBeenCalledWith(
      '--mower-surface',
      mowerLightCssVariables['--mower-surface']
    )
    state.config.theme = 'dark'
    await nextTick()
    for (const [name, value] of Object.entries(mowerDarkCssVariables)) {
      expect(style.setProperty).toHaveBeenCalledWith(name, value)
    }
    unmount()
    for (const name of Object.keys(mowerDarkCssVariables)) {
      expect(style.removeProperty).toHaveBeenCalledWith(name)
    }
    expect(style.removeProperty).not.toHaveBeenCalledWith('--mower-zoom')
  })

  it('commits a theme change without enumerating or waiting for other page animations', async () => {
    await mount()
    document.getAnimations.mockImplementation(() => {
      throw new Error('Theme changes must not enumerate page animations')
    })
    const root = document.documentElement
    const flushStyles = vi.fn(() => 1000)
    Object.defineProperty(root, 'offsetWidth', { get: flushStyles })

    state.config.theme = 'dark'
    expect(root.classList.contains('mower-theme-changing')).toBe(true)
    await nextTick()

    expect(state.config.theme).toBe('dark')
    expect(root.dataset.mowerTheme).toBe('dark')
    expect(root.classList.contains('mower-theme-changing')).toBe(false)
    expect(root.classList.contains('mower-theme-colours')).toBe(false)
    expect(flushStyles).toHaveBeenCalledOnce()
    expect(document.getAnimations).not.toHaveBeenCalled()
  })

  it('does not refresh styles for a repeated theme selection', async () => {
    await mount()
    const flushStyles = vi.fn(() => 1000)
    Object.defineProperty(document.documentElement, 'offsetWidth', { get: flushStyles })

    state.config.theme = 'light'
    await nextTick()
    expect(flushStyles).not.toHaveBeenCalled()

    state.config.theme = 'dark'
    await nextTick()
    expect(flushStyles).toHaveBeenCalledOnce()

    state.config.theme = 'dark'
    await nextTick()
    expect(flushStyles).toHaveBeenCalledOnce()
  })

  it('restores ordinary transitions when unmounted before committing a theme change', async () => {
    await mount()
    const root = document.documentElement
    state.config.theme = 'dark'
    expect(root.classList.contains('mower-theme-changing')).toBe(true)

    unmount()
    await nextTick()

    expect(root.classList.contains('mower-theme-changing')).toBe(false)
    expect(root.dataset.mowerTheme).toBeUndefined()
    expect(root.dataset.windowShellTheme).toBeUndefined()
  })

  it('finishes only the last update when theme bindings change repeatedly in one frame', async () => {
    await mount()
    const root = document.documentElement
    state.config.theme = 'dark'
    state.config.theme = 'light'
    state.config.theme = 'dark'
    expect(root.classList.remove).not.toHaveBeenCalled()

    await nextTick()
    expect(state.config.theme).toBe('dark')
    expect(root.dataset.mowerTheme).toBe('dark')
    expect(root.classList.remove).toHaveBeenCalledExactlyOnceWith('mower-theme-changing')
  })

  it('restores transitions after a same-frame switch back to the initial theme', async () => {
    await mount()
    const root = document.documentElement
    state.config.theme = 'dark'
    state.config.theme = 'light'
    expect(root.classList.contains('mower-theme-changing')).toBe(true)

    await nextTick()
    expect(root.classList.contains('mower-theme-changing')).toBe(false)
    expect(root.classList.remove).toHaveBeenCalledExactlyOnceWith('mower-theme-changing')
  })

  it('commits component colours before restoring CSS transitions', async () => {
    let renderedTheme
    let themeAtStyleCommit
    const renderer = createRenderer({
      createElement: () => ({}),
      createText: () => ({}),
      createComment: () => ({}),
      setText: () => {},
      setElementText: () => {},
      parentNode: () => null,
      nextSibling: () => null,
      patchProp(_element, key, _previous, value) {
        if (key === 'data-theme') renderedTheme = value
      },
      insert: () => {},
      remove: () => {}
    })
    const app = renderer.createApp({
      setup() {
        const component = App.setup({}, { expose: () => {} })
        return () => h('main', { 'data-theme': component.theme.value })
      }
    })
    app.mount({})
    await nextTick()
    Object.defineProperty(document.documentElement, 'offsetWidth', {
      get() {
        themeAtStyleCommit = renderedTheme
        return 1000
      }
    })

    state.config.theme = 'dark'
    await nextTick()
    expect(renderedTheme).toBe('dark')
    expect(themeAtStyleCommit).toBe('dark')
    app.unmount()
  })

  it.each([false, true])(
    'provides the Mower menu outside the native shell: %s',
    async (nativeShell) => {
      state.shellActive = nativeShell
      const component = await mount()
      const html = await renderShell(component)
      if (nativeShell) expect(html).not.toContain('class="app-menu-header"')
      else expect(html).toMatch(/<header[^>]*class="app-menu-header"[^>]*style="display:none;"/)
      expect(html.includes('data-app-menus')).toBe(!nativeShell)
      if (!nativeShell) {
        expect(html).toContain('data-menu-mode="brand"')
        expect(html.indexOf('class="sidebar-brand')).toBeLessThan(html.indexOf('data-app-menus'))
      }
    }
  )

  it('hides the Mower menu in the icon rail and restores it when expanded, hidden or mobile', async () => {
    const component = await mount()
    component.sidebarCollapsed.value = true
    let html = await renderShell(component)
    expect(html).toMatch(/<header[^>]*class="app-menu-header"[^>]*style="display:none;"/)
    expect(html).toContain('data-menu-active="false"')
    expect(html).not.toContain('data-menu-active="true"')
    component.sidebarCollapsed.value = false
    html = await renderShell(component)
    expect(html.match(/data-menu-active="true"/g)).toHaveLength(1)
    await component.handleViewAction('toggle-sidebar')
    html = await renderShell(component)
    expect(html).toContain('class="app-menu-header"')
    expect(html.match(/data-menu-active="true"/g)).toHaveLength(1)
    expect(html).not.toContain('data-menu-active="false"')
    await component.handleViewAction('toggle-sidebar')
    html = await renderShell(component)
    expect(html).toMatch(/<header[^>]*class="app-menu-header"[^>]*style="display:none;"/)
    expect(html.match(/data-menu-active="true"/g)).toHaveLength(1)
    component.isMobileNav.value = true
    html = await renderShell(component)
    expect(html).toContain('class="app-menu-header"')
    expect(html.match(/data-menu-active="true"/g)).toHaveLength(1)
    expect(html).toContain('data-menu-mode="brand"')
  })

  it.each(['log', 'doc', 'plan', 'settings', 'report'])(
    'uses the same browser header on the mobile %s page',
    async (routeName) => {
      state.route.name = routeName
      state.gui.halloweenMode = 'on'
      window.innerWidth = 390
      document.documentElement.clientWidth = 390
      const component = await mount()
      const html = await renderShell(component)
      expect(html).toMatch(/<header[^>]*class="app-menu-header"[^>]*>/)
      expect(html).toContain('--halloween-header-height:36px')
      expect(html).toContain('halloween-backdrop__canopy')
      expect(html.match(/data-menu-active="true"/g)).toHaveLength(1)
      expect(html.indexOf('class="app-menu-header"')).toBeLessThan(
        html.indexOf('class="outer-layout"')
      )
    }
  )

  it('switches the mounted navigation between Christmas, Halloween and the regular theme', async () => {
    const component = await mount()

    state.gui.christmasMode = 'on'
    await nextTick()
    const christmas = await renderShell(component)
    expect(christmas).toContain('provider--christmas')
    expect(christmas).toContain('christmas-shell')
    expect(christmas).not.toContain('halloween-backdrop')

    state.gui.christmasMode = 'auto'
    state.gui.halloweenMode = 'on'
    await nextTick()
    const halloween = await renderShell(component)
    expect(halloween).toContain('provider--halloween')
    expect(halloween).not.toContain('christmas-shell')

    state.gui.christmasMode = 'off'
    state.gui.halloweenMode = 'off'
    await nextTick()
    const regular = await renderShell(component)
    expect(regular).not.toMatch(/provider--(christmas|halloween)/)
    expect(regular).not.toMatch(/(christmas|halloween)-shell/)
  })

  it('uses the available width after zoom for popups outside the app shell', async () => {
    const component = await mount()
    window.innerWidth = 1062
    component.apply_zoom(1.25)
    expect(document.documentElement.dataset.mowerCompact).toBeDefined()
    window.innerWidth = 1063
    component.actions_on_resize()
    expect(document.documentElement.dataset.mowerCompact).toBeUndefined()
    component.apply_zoom(1.5)
    expect(document.documentElement.dataset.mowerCompact).toBeDefined()
    unmount()
    expect(document.documentElement.dataset.mowerCompact).toBeUndefined()
  })

  it('opens and closes the mobile drawer from the Mower menu', async () => {
    state.gui.halloweenMode = 'on'
    window.innerWidth = 390
    document.documentElement.clientWidth = 390
    const component = await mount()
    component.handleViewAction('toggle-sidebar')
    expect(component.mobileMenuOpen.value).toBe(true)
    component.handleViewAction('toggle-sidebar')
    expect(component.mobileMenuOpen.value).toBe(false)
    expect(state.mower.running).toBe(false)
  })

  it.each([
    [750, 1, false, true],
    [600, 1.5, false, false],
    [1000, 1, false, true],
    [390, 1, true, false]
  ])(
    'adapts the header at width=%s, zoom=%s, native=%s, sidebar hidden=%s',
    async (width, zoom, nativeShell, hidden) => {
      state.gui.halloweenMode = 'on'
      state.config.webview.scale = zoom
      state.shellActive = nativeShell
      window.innerWidth = width
      document.documentElement.clientWidth = width
      const component = await mount()
      component.sidebarHidden.value = hidden
      const html = await renderShell(component)
      expect(component.mobileBrowser.value).toBe(!nativeShell && width / zoom < 850)
      expect(html.includes('provider--mobile-browser')).toBe(!nativeShell && width / zoom < 850)
      expect(html.includes('class="app-menu-header"')).toBe(!nativeShell)
      expect(html.includes('data-app-menus')).toBe(!nativeShell)
      expect(html).toContain('--halloween-header-height:36px')
    }
  )

  it('keeps instance management out of instance windows even with a native bridge', async () => {
    const getInstances = vi.fn()
    window.pywebview = { api: { get_instances: getInstances } }
    const component = await mount()
    expect(component.appMenuProps.value).not.toHaveProperty('showInstanceMenu')
    expect(getInstances).not.toHaveBeenCalled()
    expect(state.client.get.mock.calls.some(([url]) => /\/instances(?:\/|$)/.test(url))).toBe(false)
  })

  it('opens shared help actions without changing task execution', async () => {
    const component = await mount()
    const requests = state.client.get.mock.calls.length
    await component.openHelp('feedback')
    expect(component.showFeedback.value).toBe(true)
    component.openHelp('documentation')
    expect(state.router.push).toHaveBeenCalledWith({ name: 'doc' })
    component.openHelp('about')
    expect(component.helpSection.value).toBe('about')
    component.openHelp('changelog')
    expect(component.helpSection.value).toBe('changelog')
    expect(state.client.get.mock.calls.length).toBe(requests)
    expect(state.mower.running).toBe(false)
  })

  it('expands the sidebar when editing starts in the icon rail', async () => {
    const component = await mount()
    component.sidebarCollapsed.value = true
    component.expandSidebar()
    expect(component.sidebarCollapsed.value).toBe(false)
    expect(component.userToggledSidebar.value).toBe(true)
  })

  async function useAllSettingsRouter(initial = '/') {
    const stubRoutes = (records) =>
      records.map(({ component, children, ...record }) => ({
        ...record,
        ...(component && { component: { render: () => null } }),
        ...(children && { children: stubRoutes(children) })
      }))
    const router = createRouter({ history: createMemoryHistory(), routes: stubRoutes(routes) })
    await router.push(initial)
    state.router = router
    state.route = reactive({
      get name() {
        return router.currentRoute.value.name
      },
      get meta() {
        return router.currentRoute.value.meta
      },
      get fullPath() {
        return router.currentRoute.value.fullPath
      }
    })
    return router
  }

  it.each(['/settings', '/mowersettings?token=existing#interface', '/tasks/long'])(
    'keeps the expanded sidebar for a direct visit to %s',
    async (path) => {
      const router = await useAllSettingsRouter(path)
      const component = await mount()
      expect(router.currentRoute.value.meta.configurationPage).toBeTruthy()
      expect(component.sidebarCollapsed.value).toBe(false)
      expect(component.sidebarHidden.value).toBe(false)
      expect(component.mobileMenuOpen.value).toBe(false)
      const html = await renderShell(component)
      expect(html).toContain('data-collapsed="false"')
      expect(html).toContain('data-sidebar="main"')
    }
  )

  it.each([
    [900, 1],
    [1200, 1],
    [1600, 1.25]
  ])(
    'leaves the sidebar as it was when opening settings at %spx and zoom %s',
    async (width, zoom) => {
      window.innerWidth = width
      const router = await useAllSettingsRouter()
      const component = await mount()
      document.documentElement.style.zoom = String(zoom)
      component.actions_on_resize()
      expect(component.sidebarCollapsed.value).toBe(false)
      await router.push('/settings')
      expect(component.sidebarCollapsed.value).toBe(false)
      await router.push('/tasks')
      expect(component.sidebarCollapsed.value).toBe(false)
      document.documentElement.style.zoom = '1'
      expect(component.userToggledSidebar.value).toBe(false)
    }
  )

  it.each([false, true])(
    'keeps a manual sidebar choice (collapsed %s) across settings and task configuration',
    async (collapsed) => {
      window.innerWidth = 1200
      const router = await useAllSettingsRouter()
      const component = await mount()
      component.sidebarCollapsed.value = !collapsed
      component.toggleSidebar()
      expect(component.sidebarCollapsed.value).toBe(collapsed)
      for (const path of ['/settings', '/settings/updates', '/tasks/long', '/plan-editor']) {
        await router.push(path)
        expect(component.sidebarCollapsed.value).toBe(collapsed)
      }
      component.actions_on_resize()
      expect(component.sidebarCollapsed.value).toBe(collapsed)
      expect(component.userToggledSidebar.value).toBe(true)
    }
  )

  it('keeps automatic responsive collapsing on configuration pages', async () => {
    const router = await useAllSettingsRouter()
    const component = await mount()
    await router.push('/settings')
    expect(component.userToggledSidebar.value).toBe(false)
    window.innerWidth = 720
    component.actions_on_resize()
    expect(component.sidebarCollapsed.value).toBe(true)
    window.innerWidth = 1200
    component.actions_on_resize()
    expect(component.sidebarCollapsed.value).toBe(false)
  })

  it.each([false, true])(
    'keeps the mobile drawer state when entering all settings (open %s)',
    async (open) => {
      window.innerWidth = 600
      const router = await useAllSettingsRouter()
      const component = await mount()
      expect(component.isMobileNav.value).toBe(true)
      component.mobileMenuOpen.value = open
      const collapsed = component.sidebarCollapsed.value
      await router.push('/settings')
      expect(component.mobileMenuOpen.value).toBe(open)
      expect(component.sidebarCollapsed.value).toBe(collapsed)
      expect(component.sidebarHidden.value).toBe(false)
    }
  )

  it('hides and restores the desktop sidebar without changing its collapse or task state', async () => {
    const component = await mount()
    component.sidebarCollapsed.value = true
    const requests = state.client.get.mock.calls.length
    await component.handleViewAction('toggle-sidebar')
    expect(component.sidebarVisible.value).toBe(false)
    expect(component.sidebarHidden.value).toBe(true)
    expect(component.sidebarCollapsed.value).toBe(true)
    await component.handleViewAction('toggle-sidebar')
    expect(component.sidebarVisible.value).toBe(true)
    expect(component.sidebarCollapsed.value).toBe(true)
    expect(state.client.get.mock.calls.length).toBe(requests)
    expect(state.mower.running).toBe(false)
  })

  it('opens sidebar editing while preserving the hidden sidebar on a configuration page', async () => {
    const component = await mount()
    state.route.meta.configurationPage = 'settings'
    component.sidebarHidden.value = true
    component.sidebarCollapsed.value = true
    await component.handleViewAction('edit-sidebar')
    expect(component.sidebarHidden.value).toBe(true)
    expect(component.sidebarCollapsed.value).toBe(true)
    expect(component.sidebarEditorOpen.value).toBe(true)
    const html = await renderShell(component)
    expect(html).toContain('data-sidebar-editor="true"')
    expect(state.router.push).not.toHaveBeenCalled()
  })

  it('uses the mobile drawer for toggling and an independent window for editing', async () => {
    const component = await mount()
    component.isMobileNav.value = true
    await component.handleViewAction('toggle-sidebar')
    expect(component.mobileMenuOpen.value).toBe(true)
    expect(component.sidebarVisible.value).toBe(true)
    await component.handleViewAction('toggle-sidebar')
    expect(component.mobileMenuOpen.value).toBe(false)
    await component.handleViewAction('edit-sidebar')
    expect(component.mobileMenuOpen.value).toBe(false)
    expect(component.sidebarEditorOpen.value).toBe(true)
  })

  it('initializes sidebar storage after installing authentication and forwards group requests', async () => {
    state.sidebarInitialize.mockImplementation(async () => {
      expect(state.client.defaults.headers.common).toHaveProperty('token')
      expect(state.client.defaults.headers.common['X-Mower-Config-Generation']).toBe('0')
      return true
    })
    const component = await mount()
    expect(state.sidebarInitialize).toHaveBeenCalled()
    const request = { action: 'rename-group', groupKey: 'daily' }
    await component.openSidebarEditor(request)
    expect(component.sidebarEditorRequest.value).toEqual(request)
    expect(component.sidebarEditorOpen.value).toBe(true)
  })

  it('restores a fully expanded sidebar using the native control after hiding it', async () => {
    const component = await mount()
    component.sidebarCollapsed.value = true
    component.sidebarHidden.value = true
    component.toggleSidebar()
    expect(component.sidebarHidden.value).toBe(false)
    expect(component.sidebarCollapsed.value).toBe(false)
  })

  async function openEntry(loadPage) {
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: '/', component: loadPage }]
    })
    router.onError(() => {})
    state.router = router
    // 内存路由从插件安装时开始导航。入口仍负责选择 Token 表单或 App。
    let root, navigation
    createApp.mockImplementationOnce((options) => {
      root = options
      return {
        use(plugin) {
          if (plugin === router) navigation = router.push('/').catch((error) => error)
        },
        provide() {},
        mount() {}
      }
    })
    vi.resetModules()
    await import('./main.js')
    return { root, navigation }
  }

  it.each(['before', 'after'])(
    'offers reload when the first route import rejects %s configuration finishes',
    async (order) => {
      const page = deferred()
      const config = deferred()
      state.config.load_config.mockReturnValue(config.promise)
      window.location.reload = vi.fn()
      const { root, navigation } = await openEntry(() => page.promise)
      const mounting = mount({
        get firstPageFailed() {
          return root.render().props.firstPageFailed
        }
      })
      await vi.waitFor(() => expect(state.config.load_config).toHaveBeenCalledOnce())
      if (order === 'after') {
        config.resolve()
        await mounting
      }
      const failure = new Error('page chunk unavailable')
      page.reject(failure)
      expect(await navigation).toBe(failure)
      await nextTick()
      expect(state.loaded.value).toBe(order === 'after')
      expect(failBoot).toHaveBeenCalledExactlyOnceWith('首个页面加载失败，请重新加载。')
      expect(component.startupError.value).toContain('首个页面加载失败')
      config.resolve()
      await mounting
      const html = await renderShell(component)
      expect(html).toContain('首个页面加载失败')
      expect(html).toMatch(/<button[^>]*>[\s\S]*?重新加载[\s\S]*?<\/button>/)
      component.reloadPage()
      expect(window.location.reload).toHaveBeenCalledOnce()
    }
  )

  it('offers reload on a configuration failure after the relay token form has released the screen', async () => {
    Object.assign(window.location, {
      protocol: 'https:',
      hostname: 'example.free.mower.work',
      port: '58000'
    })
    const stored = new Map()
    window.sessionStorage = {
      getItem: (key) => stored.get(key),
      setItem: (key, value) => stored.set(key, value)
    }
    document.querySelector = () => ({ content: 'test-build' })
    const { root, navigation } = await openEntry(async () => ({ render: () => null }))
    await navigation
    const tokenPage = root.render()
    tokenPage.props.onVnodeMounted()
    expect(releaseBoot).toHaveBeenCalledExactlyOnceWith('app')
    const form = tokenPage.type.setup({}, { expose() {}, emit: tokenPage.props.onReady })
    form.value.value = 'test-token'
    state.client.get.mockRejectedValueOnce({ response: { status: 403 } })
    await form.verify()
    expect(root.render().type).toBe(tokenPage.type)
    expect(form.error.value).toBe('实例 Token 不正确')
    await form.verify()
    expect(state.client.get).toHaveBeenLastCalledWith('/getwatermark', {
      headers: { token: 'test-token' },
      timeout: 10000
    })
    expect(root.render().type).not.toBe(tokenPage.type)
    state.config.load_config.mockRejectedValue(new Error('读取超时'))
    window.location.reload = vi.fn()
    const logged = vi.spyOn(console, 'error').mockImplementation(() => {})
    try {
      const component = await mount(root.render().props)
      expect(state.client.defaults.headers.common.token).toBe('test-token')
      const html = await renderShell(component)
      expect(html).toContain('读取超时')
      expect(html).toContain('重新加载')
      expect(state.loaded.value).toBe(false)
      component.reloadPage()
      expect(window.location.reload).toHaveBeenCalledOnce()
    } finally {
      logged.mockRestore()
    }
  })

  it('leaves the application unloaded when profile bootstrap fails', async () => {
    state.client.get.mockRejectedValueOnce(new Error('配置服务不可用'))
    const component = await mount()
    expect(state.loaded.value).toBe(false)
    expect(state.config.load_config).not.toHaveBeenCalled()
    expect(state.plan.load_plan).not.toHaveBeenCalled()
    expect(state.mower.get_running).not.toHaveBeenCalled()
    expect(state.client.post).not.toHaveBeenCalled()
    expect(component.configProfiles.error.value).toBe('配置服务不可用')
    expect(state.client.defaults.headers.common['X-Mower-Config-Generation']).toBeUndefined()
  })

  it.each(['code', 'error'])(
    'freezes ordinary autosave conflicts using %s and ejects the handler',
    async (field) => {
      const component = await mount()
      const failure = {
        response: {
          status: 409,
          data: { [field]: 'configuration_changed', message: '配置已在其他页面切换' }
        }
      }
      await expect(state.responseRejected(failure)).rejects.toBe(failure)
      expect(component.configProfiles.stale.value).toBe(true)
      for (const store of [state.config, state.plan, state.rescuePlan])
        expect(store.autosave_paused).toBe(true)
      expect(state.client.defaults.headers.common['X-Mower-Config-Generation']).toBe('0')
      unmount()
      expect(state.client.interceptors.response.eject).toHaveBeenCalledWith(17)
    }
  )

  it('never restarts a stopped desktop task on mount, refresh or reopening', async () => {
    for (let i = 0; i < 3; i++) {
      await mount()
      expect(state.loaded.value).toBe(true)
      expect(state.mower.running).toBe(false)
      expect(state.mower.log_lines).toEqual(['existing log'])
      expect(state.client.get.mock.calls.every(([url]) => url.endsWith('/config-profiles'))).toBe(
        true
      )
      expect(state.resource.installResource).not.toHaveBeenCalled()
      unmount()
    }
    expect(state.mower.get_running).toHaveBeenCalledTimes(3)
  })

  it.each([null, '<html>offline</html>', { status: 'unknown' }])(
    'does not start tasks when the initial worker status is invalid (%j)',
    async (data) => {
      const { useMowerStore } = await vi.importActual('@/stores/mower')
      setActivePinia(createPinia())
      state.mower = useMowerStore()
      state.mower.listen_ws = vi.fn()
      const originalGet = state.client.get.getMockImplementation()
      state.client.get.mockImplementation(async (url, options) =>
        url.endsWith('/status') ? { data } : originalGet(url, options)
      )
      const logged = vi.spyOn(console, 'error').mockImplementation(() => {})
      try {
        const page = await mount()
        expect(state.client.get.mock.calls.some(([url]) => url.endsWith('/start/0'))).toBe(false)
        expect(state.loaded.value).toBe(false)
        expect(page.startupError.value).toContain('无法识别运行状态')
        expect(state.mower.status_ready).toBe(false)
      } finally {
        logged.mockRestore()
        state.mower.$dispose()
      }
    }
  )

  it('retains the page startup fallback for hosts without desktop startup ownership', async () => {
    state.mower.get_running.mockImplementation(async () => {})
    await mount()
    expect(state.mower.clear_legacy_logs).toHaveBeenCalledOnce()
    expect(state.client.get).toHaveBeenCalledWith(expect.stringContaining('/start/0'))
    expect(state.resource.installResource).toHaveBeenCalledOnce()
  })

  it('still opens the existing update-completion modal automatically', async () => {
    state.loadUpdateNotice.mockResolvedValue({ should_show: true })
    await mount()
    expect(component.showUpdateNoticeModal.value).toBe(true)
  })

  it('dismisses the update notice immediately and acknowledges the displayed version', async () => {
    const acknowledgement = deferred()
    state.ackUpdateNotice.mockReturnValue(acknowledgement.promise)
    const component = await mount()
    component.showUpdateNoticeModal.value = true
    const closing = component.handleUpdateNoticeAck()
    expect(component.showUpdateNoticeModal.value).toBe(false)
    expect(state.ackUpdateNotice).toHaveBeenCalledExactlyOnceWith('4.1.6-alpha.15')
    acknowledgement.resolve()
    await closing
  })

  it('keeps the interface accessible when acknowledging an update notice fails', async () => {
    const error = new Error('offline')
    const logged = vi.spyOn(console, 'error').mockImplementation(() => {})
    state.ackUpdateNotice.mockRejectedValue(error)
    const component = await mount()
    component.showUpdateNoticeModal.value = true
    try {
      await component.handleUpdateNoticeAck()
      expect(component.showUpdateNoticeModal.value).toBe(false)
      expect(logged).toHaveBeenCalledWith('failed to acknowledge update notice', error)
    } finally {
      logged.mockRestore()
    }
  })

  it('dismisses an update notice without a version without sending an acknowledgement', async () => {
    const component = await mount()
    state.updateNotice.current_version = ''
    component.showUpdateNoticeModal.value = true
    await component.handleUpdateNoticeAck()
    expect(component.showUpdateNoticeModal.value).toBe(false)
    expect(state.ackUpdateNotice).not.toHaveBeenCalled()
  })

  it('loads the schedule in parallel and retains the complete initialization barrier', async () => {
    const config = deferred()
    const plan = deferred()
    const operators = deferred()
    const status = deferred()
    state.config.load_config.mockReturnValue(config.promise)
    state.plan.load_plan.mockReturnValue(plan.promise)
    state.plan.load_operators.mockReturnValue(operators.promise)
    state.mower.get_running.mockReturnValue(status.promise)
    const mounting = mount()
    try {
      await vi.waitFor(() => expect(state.plan.load_plan).toHaveBeenCalledOnce())
      expect(state.config.load_config).toHaveBeenCalledOnce()
      expect(state.plan.load_operators).toHaveBeenCalledOnce()
      expect(state.mower.get_running).toHaveBeenCalledOnce()
      expect(state.loaded.value).toBe(false)
      config.resolve()
      plan.resolve()
      operators.resolve()
      await nextTick()
      expect(state.loaded.value).toBe(false)
      expect(state.mower.listen_ws).not.toHaveBeenCalled()
      status.resolve()
      await mounting
      expect(state.loaded.value).toBe(true)
      expect(state.mower.listen_ws).toHaveBeenCalledOnce()
    } finally {
      config.resolve()
      plan.resolve()
      operators.resolve()
      status.resolve()
      await mounting
    }
  })

  it('shows the page while setting options and the update notice are still loading', async () => {
    const shop = deferred()
    const items = deferred()
    const notice = deferred()
    state.config.load_shop.mockReturnValue(shop.promise)
    state.config.load_item.mockReturnValue(items.promise)
    state.loadUpdateNotice.mockReturnValue(notice.promise)
    const mounting = mount()
    try {
      await vi.waitFor(() => expect(state.loaded.value).toBe(true))
      expect(state.mower.listen_ws).toHaveBeenCalledOnce()
      expect(component.showUpdateNoticeModal.value).toBe(false)
      notice.resolve({ should_show: true })
      await vi.waitFor(() => expect(component.showUpdateNoticeModal.value).toBe(true))
    } finally {
      shop.resolve()
      items.resolve()
      notice.resolve({ should_show: false })
      await mounting
    }
  })

  it.each(['load_shop', 'load_item'])('keeps the page usable when %s fails', async (load) => {
    const error = new Error('options unavailable')
    const report = vi.spyOn(console, 'error').mockImplementation(() => {})
    state.config[load].mockRejectedValue(error)
    try {
      await mount()
      expect(state.loaded.value).toBe(true)
      expect(state.mower.listen_ws).toHaveBeenCalledOnce()
      expect(report).toHaveBeenCalledWith('failed to load setting options', error)
    } finally {
      report.mockRestore()
    }
  })

  it('keeps update-notice failures separate from page initialization', async () => {
    const error = new Error('notice unavailable')
    const report = vi.spyOn(console, 'error').mockImplementation(() => {})
    state.loadUpdateNotice.mockRejectedValue(error)
    try {
      await mount()
      expect(state.loaded.value).toBe(true)
      expect(state.mower.listen_ws).toHaveBeenCalledOnce()
      expect(component.showUpdateNoticeModal.value).toBe(false)
      expect(report).toHaveBeenCalledWith('failed to load update notice', error)
    } finally {
      report.mockRestore()
    }
  })

  it('keeps host fallback startup behind resource installation and refreshed data', async () => {
    const installation = deferred()
    const refreshedItems = deferred()
    const notice = deferred()
    state.mower.get_running.mockImplementation(async () => {})
    state.resource.installResource.mockReturnValue(installation.promise)
    state.config.load_item.mockResolvedValueOnce().mockReturnValueOnce(refreshedItems.promise)
    state.loadUpdateNotice.mockReturnValue(notice.promise)
    const mounting = mount()
    try {
      await vi.waitFor(() => expect(state.resource.installResource).toHaveBeenCalledOnce())
      expect(state.loaded.value).toBe(true)
      expect(state.client.get).not.toHaveBeenCalledWith(expect.stringContaining('/start/0'))
      installation.resolve(true)
      await vi.waitFor(() => expect(state.config.load_item).toHaveBeenCalledTimes(2))
      expect(state.client.get).not.toHaveBeenCalledWith(expect.stringContaining('/start/0'))
      refreshedItems.resolve()
      await mounting
      expect(state.client.get.mock.calls.filter(([url]) => url.endsWith('/start/0'))).toHaveLength(
        1
      )
    } finally {
      installation.resolve(true)
      refreshedItems.resolve()
      notice.resolve({ should_show: false })
      await mounting
    }
  })

  it('preserves saved configuration and complete schedule data during concurrent initialization', async () => {
    const [{ useConfigStore }, { usePlanStore }] = await Promise.all([
      vi.importActual('@/stores/config'),
      vi.importActual('@/stores/plan')
    ])
    setActivePinia(createPinia())
    state.config = useConfigStore()
    state.plan = usePlanStore()
    state.mower.updates_enabled = false
    const config = deferred()
    const plan = deferred()
    const weeklyPlan = deferred()
    const shop = deferred()
    const items = deferred()
    const configData = {
      account: 'saved account',
      free_blacklist: '',
      reload_room: '',
      maa_mall_buy: '招聘许可',
      maa_mall_blacklist: '家具零件',
      favorite: '',
      reclamation_algorithm: {},
      secret_front: {},
      maa_weekly_plan: [],
      maa_weekly_plan_active: '默认',
      dorm_isolation: [['红', '砾']],
      resource_update: { enable: false, auto_update: false }
    }
    const planData = {
      plan_revision: 'initial',
      conf: {},
      plan1: { central: { plans: [{ agent: '阿米娅', group: '主班', replacement: ['红'] }] } },
      backup_plans: []
    }
    const profileResponse = state.client.get.getMockImplementation()
    state.client.get.mockImplementation((url, options) => {
      if (url.endsWith('/config-profiles')) return profileResponse(url)
      if (url.endsWith('/conf')) return config.promise
      if (url.endsWith('/plan')) return plan.promise
      if (url.endsWith('/weekly-plans')) return weeklyPlan.promise
      if (url.endsWith('/shop')) return shop.promise
      if (url.endsWith('/item') && options?.params?.kind === 'workshop-materials')
        return items.promise
      if (url.endsWith('/operator')) return Promise.resolve({ data: ['阿米娅', '红'] })
      throw new Error(`Unexpected request: ${url}`)
    })
    const mounting = mount()
    try {
      plan.resolve({ data: planData })
      await nextTick()
      expect(state.loaded.value).toBe(false)
      expect(state.client.post).not.toHaveBeenCalled()
      expect(state.client.patch).not.toHaveBeenCalled()
      config.resolve({ data: configData })
      await vi.waitFor(() =>
        expect(state.client.get).toHaveBeenCalledWith(expect.stringContaining('/weekly-plans'))
      )
      expect(state.loaded.value).toBe(false)
      expect(state.client.post).not.toHaveBeenCalled()
      expect(state.client.patch).not.toHaveBeenCalled()
      weeklyPlan.resolve({ data: { plans: ['默认'] } })
      await vi.waitFor(() => expect(state.loaded.value).toBe(true))
      await state.config.flush_config_saves()
      await state.plan.wait_for_plan_save()
      expect(state.client.patch).not.toHaveBeenCalled()
      expect(state.client.post).not.toHaveBeenCalled()
      state.plan.ling_xi = 2
      await nextTick()
      await state.plan.wait_for_plan_save()
      expect(state.client.post).toHaveBeenCalledExactlyOnceWith(
        expect.stringContaining('/plan'),
        expect.objectContaining({
          plan1: expect.objectContaining({
            central: expect.objectContaining({
              plans: expect.arrayContaining([
                expect.objectContaining({ agent: '阿米娅', group: '主班', replacement: ['红'] })
              ])
            })
          }),
          advanced_settings: expect.objectContaining({ dorm_isolation: [['红', '砾']] })
        }),
        { params: { plan_revision: 'initial' } }
      )
      expect(state.config.maa_mall_buy).toEqual(['招聘许可'])
      expect(state.config.maa_mall_blacklist).toEqual(['家具零件'])
      expect(state.config.shop_list).toEqual([])
      expect(state.config.item_list).toEqual([])
    } finally {
      config.resolve({ data: configData })
      plan.resolve({ data: planData })
      weeklyPlan.resolve({ data: { plans: ['默认'] } })
      shop.resolve({ data: ['招聘许可', '家具零件'] })
      items.resolve({ data: [{ name: '固源岩', rarity: 2 }] })
      await mounting
    }
    await state.config.flush_config_saves()
    expect(state.config.shop_list).toEqual([
      { value: '招聘许可', label: '招聘许可' },
      { value: '家具零件', label: '家具零件' }
    ])
    expect(state.config.item_list).toEqual([{ value: '固源岩', label: '固源岩', rarity: 2 }])
    expect(state.client.patch).not.toHaveBeenCalled()
  })

  it('preserves resource automation on non-desktop update restarts', async () => {
    state.mower.get_running.mockImplementation(async () => {
      state.mower.auto_start_handled = true
    })
    await mount()
    expect(state.client.get.mock.calls.every(([url]) => url.endsWith('/config-profiles'))).toBe(
      true
    )
    expect(state.resource.installResource).toHaveBeenCalledOnce()
  })

  it.each([false, null])('suppresses all automatic updates with permission %s', async (enabled) => {
    state.mower.updates_enabled = enabled
    await mount()
    expect(state.client.post).not.toHaveBeenCalled()
    expect(state.resource.loadResourceJob).not.toHaveBeenCalled()
    expect(state.resource.loadResourceVersion).not.toHaveBeenCalled()
    expect(state.resource.installResource).not.toHaveBeenCalled()
    expect(state.resource.loadResourceVersionLocal).toHaveBeenCalledOnce()
    expect(state.config.resource_update_enable).toBe(true)
    expect(state.config.resource_update_auto_update).toBe(true)
    expect(state.loaded.value).toBe(true)
  })

  it('navigates before requesting a device action and reopens the same editor', async () => {
    const component = await mount()
    state.client.post.mockClear()
    let finishNavigation
    state.router.push.mockImplementationOnce(
      () => new Promise((resolve) => (finishNavigation = resolve))
    )
    const opening = component.openDeviceConnection('settings')
    expect(state.router.push).toHaveBeenCalledWith('/settings/device')
    expect(component.deviceConnectionNavigation.request.value).toBeNull()
    finishNavigation()
    await opening
    const first = component.deviceConnectionNavigation.request.value
    expect(first).toEqual({ action: 'settings' })

    await component.openDeviceConnection('settings')
    expect(component.deviceConnectionNavigation.request.value).toEqual({ action: 'settings' })
    expect(component.deviceConnectionNavigation.request.value).not.toBe(first)
    expect(state.client.post).not.toHaveBeenCalled()
  })

  it.each(['running', 'deviceLocked'])(
    'rejects titlebar connection tests while %s and still opens settings',
    async (lock) => {
      const component = await mount()
      state.client.post.mockClear()
      if (lock === 'running') state.mower.running = true
      else component.deviceConnectionNavigation.locked.value = true

      await component.openDeviceConnection('test')
      expect(state.router.push).not.toHaveBeenCalled()
      expect(component.deviceConnectionNavigation.request.value).toBeNull()

      await component.openDeviceConnection('settings')
      expect(component.deviceConnectionNavigation.request.value).toEqual({ action: 'settings' })
      expect(state.client.post).not.toHaveBeenCalled()
    }
  )

  it('does not dispatch a device action when navigation is aborted', async () => {
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/', name: 'log', component: { render: () => null } },
        { path: '/settings/device', name: 'settings', component: { render: () => null } },
        { path: '/other', component: { render: () => null } }
      ]
    })
    await router.push('/other')
    router.beforeEach(() => false)
    state.router = router
    const component = await mount()

    await component.openDeviceConnection('test')

    expect(component.deviceConnectionNavigation.request.value).toBeNull()
    expect(router.currentRoute.value.path).toBe('/other')
  })

  it('dispatches again after a duplicate device-settings navigation', async () => {
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/', name: 'log', component: { render: () => null } },
        { path: '/settings/device', name: 'settings', component: { render: () => null } }
      ]
    })
    await router.push('/settings/device')
    state.router = router
    const component = await mount()

    await component.openDeviceConnection('select')

    expect(component.deviceConnectionNavigation.request.value).toEqual({ action: 'select' })
  })

  it('retains configuration drafts and selection while ordinary pages remount', async () => {
    const { descriptor } = parse(readFileSync(new URL('./App.vue', import.meta.url), 'utf8'))
    const findView = (node) =>
      node.tag === 'router-view' ? node : node.children?.map(findView).find(Boolean)
    const contentView = findView(descriptor.template.ast)
    expect(contentView).toBeTruthy()
    const drafts = []
    let ordinaryMounts = 0
    const taskPage = defineComponent({
      name: 'TaskConfigPage',
      setup() {
        const draft = reactive({ address: '', selectedId: 'devices' })
        drafts.push(draft)
        return () =>
          h('section', { 'data-task-settings': true }, [
            h('input', { 'data-device-draft': true, value: draft.address }),
            h('span', { 'data-selected-entry': draft.selectedId }, draft.selectedId)
          ])
      }
    })
    const ordinaryPage = defineComponent({
      name: 'OrdinaryPage',
      setup() {
        ordinaryMounts += 1
        return () => h('section', { 'data-ordinary-page': true })
      }
    })
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/tasks/:entry?', name: 'tasks', component: taskPage },
        { path: '/', name: 'log', component: ordinaryPage }
      ]
    })
    await router.push('/tasks')
    const node = (tag, text = '') => ({
      tag,
      text,
      props: {},
      children: [],
      parent: null,
      getRootNode() {
        let root = this
        while (root.parent) root = root.parent
        return root
      }
    })
    const renderer = createRenderer({
      createElement: (tag) => node(tag),
      createText: (text) => node('#text', text),
      createComment: (text) => node('#comment', text),
      setText: (target, text) => (target.text = text),
      setElementText: (target, text) => (target.text = text),
      parentNode: (target) => target.parent,
      nextSibling: (target) => target.parent?.children[target.parent.children.indexOf(target) + 1],
      patchProp: (target, key, _previous, value) => (target.props[key] = value),
      insert(target, parent, anchor = null) {
        if (target.parent) target.parent.children.splice(target.parent.children.indexOf(target), 1)
        target.parent = parent
        const index = anchor ? parent.children.indexOf(anchor) : -1
        parent.children.splice(index < 0 ? parent.children.length : index, 0, target)
      },
      remove(target) {
        target.parent.children.splice(target.parent.children.indexOf(target), 1)
        target.parent = null
      }
    })
    const app = renderer.createApp({
      setup: () => ({ loaded: true, releaseBoot }),
      render: compile(contentView.loc.source)
    })
    app.use(router)
    const root = node('root')
    const all = (target = root) => [target, ...target.children.flatMap(all)]
    const find = (key) => all().find((target) => target.props[key])
    app.mount(root)
    try {
      expect(releaseBoot).toHaveBeenCalledWith('first-page')
      expect(drafts).toHaveLength(1)
      const taskElement = find('data-task-settings')
      drafts[0].address = '127.0.0.1:16384'
      drafts[0].selectedId = 'recruit'
      await nextTick()
      expect(find('data-device-draft').props.value).toBe('127.0.0.1:16384')

      await router.push('/')
      await nextTick()
      expect(find('data-task-settings')).toBeUndefined()
      expect(ordinaryMounts).toBe(1)
      const ordinaryElement = find('data-ordinary-page')

      await router.push('/tasks/skland')
      await nextTick()
      expect(drafts).toHaveLength(1)
      expect(find('data-task-settings')).toBe(taskElement)
      expect(find('data-device-draft').props.value).toBe('127.0.0.1:16384')
      expect(find('data-selected-entry').props['data-selected-entry']).toBe('recruit')

      await router.push('/')
      await nextTick()
      expect(ordinaryMounts).toBe(2)
      expect(find('data-ordinary-page')).not.toBe(ordinaryElement)
    } finally {
      app.unmount()
    }
  })

  it('removes the log refresh route hook when the shell unmounts', async () => {
    const router = await useSettingsRouter('/')
    const removeHook = vi.fn()
    const afterEach = router.afterEach.bind(router)
    vi.spyOn(router, 'afterEach').mockImplementation((callback) => {
      const remove = afterEach(callback)
      return () => {
        removeHook()
        remove()
      }
    })
    await mount()
    unmount()
    expect(removeHook).toHaveBeenCalledOnce()
  })

  it.each([
    [{}, false],
    [{ configurationPage: 'settings' }, false],
    [{}, true],
    [{ configurationPage: 'tasks' }, true]
  ])('keeps the same sidebar width and brand for %s, collapsed %s', async (meta, collapsed) => {
    state.route.meta = meta
    const component = await mount()
    component.sidebarCollapsed.value = collapsed
    const html = await renderShell(component)
    expect(html).toContain('data-sidebar="main"')
    expect(html).toContain('data-width="210"')
    expect(html).toContain(`data-collapsed="${collapsed}"`)
    expect(html).toContain('class="sidebar-brand')
    expect(html).toContain(`aria-expanded="${!collapsed}" aria-controls="sidebar-navigation"`)
    expect(html.indexOf('class="sidebar-brand')).toBeLessThan(html.indexOf('data-sidebar="main"'))
  })

  it('keeps the native sidebar text without repeating the titlebar logo or leaving a collapsed header', async () => {
    state.shellActive = true
    state.shellMetadata.version = '4.1.6-alpha.12'
    state.resource.info.current_display = '昨日海#1009'
    const component = await mount()
    const expanded = await renderShell(component)
    expect(expanded).toContain('sidebar-brand--text-only')
    expect(expanded).toContain('软件版本 4.1.6-alpha.12')
    expect(expanded).toContain('资源版本 昨日海#1009')
    expect(expanded).not.toContain('<img')
    component.toggleSidebar()
    const collapsed = await renderShell(component)
    expect(collapsed).not.toContain('class="sidebar-brand')
    expect(collapsed).toContain('data-sidebar="main"')
  })

  it('keeps live resource and software versions in the pinned sidebar brand', async () => {
    state.shellMetadata.version = '4.1.6-alpha.12 - 昨日海#1009'
    state.resource.info.current_display = '昨日海#1009'
    const component = await mount()
    expect(component.softwareVersion.value).toBe('4.1.6-alpha.12')
    expect(component.resourceVersion.value).toBe('昨日海#1009')
    const html = await renderShell(component)
    expect(html).toContain('软件版本 4.1.6-alpha.12')
    expect(html).toContain('资源版本 昨日海#1009')
    state.resource.info.current_display = '海渊巡游#1017'
    expect(component.resourceVersion.value).toBe('海渊巡游#1017')
    expect(component.windowTitleVersion.value).toBe('4.1.6-alpha.12 - 海渊巡游#1017')
    state.resource.info.current_display = ''
    expect(component.resourceVersion.value).toBe('')
    expect(component.windowTitleVersion.value).toBe('4.1.6-alpha.12')
    const withoutResource = await renderShell(component)
    expect(withoutResource).not.toContain('资源版本 昨日海#1009')
    expect(withoutResource).not.toContain('资源版本 海渊巡游#1017')
    component.toggleSidebar()
    expect(component.sidebarCollapsed.value).toBe(true)
    expect(component.userToggledSidebar.value).toBe(true)
  })

  it.each([false, true])(
    'uses actual deployment for the sidebar badge (mobile %s)',
    async (mobile) => {
      state.shellMetadata.version = '4.1.6-alpha.12.gdeadbeef+deadbee'
      state.mower.deployment = 'source'
      const component = await mount()
      component.isMobileNav.value = mobile
      component.mobileMenuOpen.value = mobile
      const source = await renderShell(component)
      expect(source).toContain('sidebar-brand-channel--source')
      expect(source).toContain('源码启动')
      expect(source).toContain('软件版本 4.1.6-alpha.12.gdeadbeef+deadbee')
      expect(source).not.toContain('sidebar-brand-channel--nightly')
      state.mower.deployment = 'release'
      const release = await renderShell(component)
      expect(release).toContain('sidebar-brand-channel--nightly')
      expect(release).not.toContain('sidebar-brand-channel--source')
      state.mower.deployment = null
      const unknown = await renderShell(component)
      expect(unknown).toContain('sidebar-brand-channel--nightly')
      expect(unknown).not.toContain('sidebar-brand-channel--source')
    }
  )

  it.each([false, true])(
    'uses the shared software version display preference (mobile %s)',
    async (mobile) => {
      state.shellMetadata.version = '4.1.6-alpha.12.gdeadbeef+deadbee'
      state.mower.deployment = 'source'
      state.gui.softwareVersionDisplay = 'channel'
      const component = await mount()
      component.isMobileNav.value = mobile
      component.mobileMenuOpen.value = mobile
      const channel = await renderShell(component)
      expect(badgeText(channel, 'sidebar-brand-channel')).toBe('source')
      expect(channel).toContain('点击检查软件更新')
      expect(channel).not.toContain('aria-pressed=')
      state.gui.softwareVersionDisplay = 'version'
      const version = await renderShell(component)
      expect(badgeText(version, 'sidebar-brand-channel')).toBe('4.1.6-alpha.12.gdeadbeef+deadbee')
      expect(version).toContain('点击检查软件更新')
      expect(state.gui.setSoftwareVersionDisplay).not.toHaveBeenCalled()
      expect(state.gui.load).toHaveBeenCalledOnce()
    }
  )

  it.each([false, true])(
    'uses active finite activity deadlines for installed resource colors (mobile %s)',
    async (mobile) => {
      const now = Date.now() / 1000
      state.resource.info.current_display = '当前资源'
      state.resource.info.current_metadata = {
        activity: { name: '昨日海', time: now + 86400, endTime: now + 172800 }
      }
      const component = await mount()
      component.isMobileNav.value = mobile
      component.mobileMenuOpen.value = mobile
      const upcoming = await renderShell(component)
      expect(upcoming).not.toContain('sidebar-brand-resource--dated')
      expect(upcoming).not.toContain('--resource-badge-hue:')
      expect(upcoming).toContain('活动开始：')
      state.resource.info.current_metadata = {
        activity: { name: '昨日海', time: now - 172800, endTime: now - 86400 }
      }
      const ended = await renderShell(component)
      expect(ended).not.toContain('sidebar-brand-resource--dated')
      expect(ended).not.toContain('--resource-badge-hue:')
      expect(ended).toContain('当前资源中没有未结束的活动')

      const permanent = { name: '卫戍协议:规程', time: now - 60, endTime: 4092580799 }
      const later = { name: '后关闭活动', time: now - 86400, endTime: now + 259200 }
      state.resource.info.current_display = '卫戍协议:规程#1111'
      state.resource.info.current_metadata = {
        activity: permanent,
        activities: [
          permanent,
          later,
          { name: '先关闭活动', time: now - 86400, endTime: now + 86400 }
        ]
      }
      const active = await renderShell(component)
      expect(active).toContain('--resource-badge-hue:70')
      expect(badgeText(active, 'sidebar-brand-resource')).toBe('卫戍协议:规程#1111')
      expect(active).toContain('活动「先关闭活动」作战关闭')
      expect(active).toContain('活动「卫戍协议:规程」长期开放')
      expect(active).not.toContain('2099')

      state.resource.info.current_metadata = { activity: permanent, activities: [later] }
      const next = await renderShell(component)
      expect(next).toContain('--resource-badge-hue:105')
      expect(next).not.toContain('先关闭活动')

      state.resource.info.current_metadata = { activity: permanent, activities: [] }
      const permanentOnly = await renderShell(component)
      expect(permanentOnly).not.toContain('sidebar-brand-resource--dated')
      expect(permanentOnly).not.toContain('--resource-badge-hue:')
      expect(permanentOnly).toContain('活动「卫戍协议:规程」长期开放')
    }
  )

  it.each([
    [892, 1.5, true],
    [1440, 1.5, false]
  ])(
    'uses the available layout width for a %spx window at zoom %s',
    async (width, zoom, narrow) => {
      const component = await mount()
      window.innerWidth = width
      document.documentElement.clientWidth = width
      document.documentElement.style.zoom = String(zoom)
      component.actions_on_resize()
      expect(component.isMobileNav.value).toBe(narrow)
    }
  )
})
