import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createRenderer, createSSRApp, h, KeepAlive, nextTick, ref } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { createPinia } from 'pinia'
import { createMemoryHistory, createRouter, RouterView } from 'vue-router'
import axios from 'axios'
import { useConfigStore } from '@/stores/config'
import { useMowerStore } from '@/stores/mower'
import { useGuiStore } from '@/stores/gui'
import { routes } from '@/routes'
import { configurationTasks } from '@/configuration/catalog'
import TaskNavigation from '@/configuration/TaskNavigation.vue'
import MaaStageInventory from '@/components/MaaStageInventory.vue'
import { useGameDay } from '@/composables/gameWeekday'
import { WEEKDAYS } from '@/utils/maa_weekly_plan'
import { maaRewardFields } from '@/configuration/taskState'
// 页面在替换 window 之前导入，组件库按服务端渲染方式初始化。
import InterfaceSection from '@/configuration/sections/InterfaceSection.vue'
import TaskConfigPage from './TaskConfig.vue'
import SettingsPage from './Settings.vue'

const state = vi.hoisted(() => ({ segmented: [] }))

vi.mock('axios', () => ({ default: { get: vi.fn(), post: vi.fn(), patch: vi.fn() } }))
vi.mock('vue', async (original) => ({
  ...(await original()),
  useSSRContext: () => ({ modules: new Set() })
}))
vi.mock('naive-ui', async (original) => {
  const library = await original()
  const wrapper = (name) => ({
    inheritAttrs: false,
    props: ['value', 'checked', 'label', 'title', 'disabled', 'show'],
    setup(props, { attrs, slots }) {
      if (name === 'NTabs' && attrs['aria-label']) state.segmented.push(attrs['aria-label'])
      return () => {
        if (name === 'NModal' && !props.show) return null
        const content = [props.title, props.label, slots.header?.(), slots.label?.()]
        if (name === 'NDynamicInput') {
          content.push(
            ...(props.value || []).map((value, index) => slots.default?.({ value, index }))
          )
        } else {
          content.push(slots.default?.())
        }
        return h(
          'div',
          {
            'data-control': name,
            'aria-label': attrs['aria-label'],
            'data-checked': name === 'NSwitch' ? String(Boolean(props.value)) : undefined
          },
          content
        )
      }
    }
  })
  return {
    ...library,
    ...Object.fromEntries(
      Object.keys(library)
        .filter((name) => /^N[A-Z]/.test(name))
        .map((name) => [name, wrapper(name)])
    ),
    useDialog: () => ({}),
    useMessage: () => ({})
  }
})

let store
let currentRouter

beforeEach(() => {
  state.segmented = []
  const storage = { getItem: vi.fn(() => null), setItem: vi.fn(), removeItem: vi.fn() }
  vi.stubGlobal('sessionStorage', storage)
  vi.stubGlobal('localStorage', storage)
  vi.stubGlobal('window', { localStorage: storage, sessionStorage: storage })
})

afterEach(() => {
  store?.$dispose()
  vi.clearAllMocks()
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

// 按页面地址渲染：路由解析出的页面组件就是用户在该地址看到的页面。
async function render(path, overrides = {}, { updatesEnabled = true, gui = {}, page } = {}) {
  const router = createRouter({ history: createMemoryHistory(), routes })
  currentRouter = router
  await router.push(path)
  const Page =
    page ?? { tasks: TaskConfigPage, settings: SettingsPage }[router.currentRoute.value.name]
  const app = createSSRApp({ render: () => h(Page) })
  app.use(createPinia())
  app.use(router)
  app.provide('axios', axios)
  app.provide('loaded', ref(false))
  app.provide('mobile', ref(false))
  store = app.runWithContext(() => useConfigStore())
  app.runWithContext(() => useMowerStore()).updates_enabled = updatesEnabled
  Object.assign(
    app.runWithContext(() => useGuiStore()),
    gui
  )
  Object.assign(store, {
    runtime_platform: 'windows',
    simulator: { name: 'MuMu12', wait_time: 75 },
    device_profile: { preset_id: 'windows.mumu12' },
    tap_to_launch_game: { mode: 'custom', command: 'saved-command', x: 200, y: 300 },
    run_order_grandet_mode: { enable: true, buffer_time: 25, back_to_index: true },
    waiting_scene: { LOADING: [3, 6] },
    skland_info: [],
    maa_path: 'D:/MAA',
    maa_long_task_type: 'sf',
    ...overrides
  })
  await router.isReady()
  return renderToString(app)
}

const switchLabels = (html) =>
  [...html.matchAll(/data-control="NSwitch" aria-label="([^"]+)"/g)].map((match) => match[1])
// 右侧导航中一项任务所在的一行。
// 页面分成左侧的任务内容和右侧的任务导航。
const contentPart = (html) => html.split('class="task-config-aside"')[0]
const navigationPart = (html) => html.split('class="task-config-aside"')[1]
const navRow = (html, id) => html.split(`data-task-nav="${id}"`)[1].split('</li>')[0]
// 左侧连续页面中一项任务的那一页。
const pagePart = (html, id) => html.split(`data-task-page="${id}"`)[1].split('data-task-page=')[0]
// 设置页：左侧是连续排列的分类，右侧是分类导航。
const settingsNavigation = (html) => html.split('class="settings-config-aside"')[1]
const settingsNavRow = (html, id) => html.split(`data-settings-nav="${id}"`)[1].split('</li>')[0]
const settingsPart = (html, id) =>
  html.split(`data-settings-section="${id}"`)[1].split('data-settings-section=')[0]
// 启用任务的开关；任务参数中也有以“启用”开头的开关，例如刷理智的“启用库存选关”。
const taskSwitches = (html) =>
  switchLabels(html).filter((label) =>
    configurationTasks.some((task) => label === `启用${task.title}`)
  )
const titleSwitches = (html) =>
  [...html.matchAll(/<button[^>]*role="switch"[^>]*aria-label="([^"]+)"/g)].map((match) => match[1])

// 只记录节点树的渲染器；滚动区域和每一页的位置由测试直接给出。
function nodeRenderer() {
  const node = (tag, text = '') => ({
    tag,
    text,
    children: [],
    parent: null,
    getRootNode() {
      let root = this
      while (root.parent) root = root.parent
      return root
    },
    scrollTop: 0,
    clientHeight: 500
  })
  const renderer = createRenderer({
    createElement: (tag) => node(tag),
    createText: (text) => node('#text', text),
    createComment: (text) => node('#comment', text),
    setText: (target, text) => (target.text = text),
    setElementText: (target, text) => (target.text = text),
    parentNode: (target) => target.parent,
    nextSibling: (target) => target.parent?.children[target.parent.children.indexOf(target) + 1],
    patchProp: () => {},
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
  return { node, renderer }
}

// combined：任务配置与设置合为一页，/tasks 和 /settings 由同一个页面显示，与 pages/Configuration.vue 相同。
async function mountTasks({ combined = false, start = '/tasks/run-order' } = {}) {
  const { node, renderer } = nodeRenderer()
  let page
  const tasks = {
    setup(props, context) {
      page = TaskConfigPage.setup(props, context)
      page.scroller.value = node('scroller')
      page.pages.value.forEach(({ task }, index) => {
        page.sectionRef(task.id)({ offsetTop: index * 1000 })
      })
      page.settingsEntries.value.forEach((section, index) => {
        page.sectionRef(section.id)({ offsetTop: (page.pages.value.length + index) * 1000 })
      })
      return () => h('main')
    }
  }
  const settings = { render: () => h('main') }
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/tasks/:entry?', component: tasks },
      { path: '/settings/:entry?', component: combined ? tasks : settings },
      { path: '/', component: settings }
    ]
  })
  const app = renderer.createApp({
    render: () =>
      h(RouterView, null, {
        default: ({ Component }) => h(KeepAlive, null, { default: () => Component })
      })
  })
  app.use(router)
  app.use(createPinia())
  app.provide('axios', axios)
  app.provide('loaded', ref(false))
  app.provide('mobile', ref(false))
  store = app.runWithContext(() => useConfigStore())
  if (combined) app.runWithContext(() => useGuiStore()).configurationLayout = 'combined'
  const root = node('root')
  await router.push(start)
  app.mount(root)
  await nextTick()
  return { app, page, router }
}

async function mountSettings(path) {
  const { node, renderer } = nodeRenderer()
  let page
  const settings = {
    setup(props, context) {
      page = SettingsPage.setup(props, context)
      page.scroller.value = node('scroller')
      page.sections.value.forEach((section, index) => {
        page.pageRef(section.id)({
          offsetTop: index * 1000,
          querySelector: () => ({ offsetHeight: 80 })
        })
      })
      return () => h('main')
    }
  }
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/settings/:entry?', component: settings },
      { path: '/tasks/:entry?', component: { render: () => h('main') } }
    ]
  })
  const app = renderer.createApp({
    render: () =>
      h(RouterView, null, {
        default: ({ Component }) => h(KeepAlive, null, { default: () => Component })
      })
  })
  app.use(router)
  app.use(createPinia())
  app.provide('axios', axios)
  app.provide('loaded', ref(false))
  app.provide('mobile', ref(false))
  store = app.runWithContext(() => useConfigStore())
  await router.push(path)
  app.mount(node('root'))
  await nextTick()
  return { app, page, router }
}

describe('task configuration page', () => {
  it('updates the task summary and inventory preview at the game day boundary', async () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-11-30T03:59:59+08:00'))
    const { node, renderer } = nodeRenderer()
    const navigation = { ...TaskNavigation, render: () => h('nav') }
    const inventory = { ...MaaStageInventory, render: () => h('section') }
    const app = renderer.createApp({
      setup() {
        const { date } = useGameDay()
        return () =>
          h('main', [
            h(navigation, { ref: 'nav' }),
            h(inventory, { ref: 'card', gameDate: date.value })
          ])
      }
    })
    const router = createRouter({ history: createMemoryHistory(), routes })
    await router.push('/tasks/stage-plan')
    app.use(router)
    app.use(createPinia())
    app.provide('axios', axios)
    app.provide('loaded', ref(false))
    app.provide('mobile', ref(false))
    store = app.runWithContext(() => useConfigStore())
    store.stage_plan_runner = 'mower'
    store.maa_weekly_plan = WEEKDAYS.map((weekday, index) => ({
      weekday,
      stage: [index === 6 ? '1-7' : 'LS-6']
    }))
    axios.get.mockResolvedValueOnce({ data: {} }).mockResolvedValueOnce({ data: {} })
    const { nav, card } = app.mount(node('root')).$refs
    const summary = () =>
      nav.$.setupState.groups
        .flatMap((group) => group.items)
        .find(({ task }) => task.id === 'stage-plan').description
    const preview = () => card.$.setupState.previewResult.stages
    try {
      await vi.advanceTimersByTimeAsync(999)
      expect(summary()).toBe('今天 1-7')
      expect(preview()).toEqual(['1-7'])
      await vi.advanceTimersByTimeAsync(1)
      expect.soft(summary()).toBe('今天 经验书')
      expect.soft(preview()).toEqual(['LS-6'])
    } finally {
      app.unmount()
    }
  })

  it('opens the requested settings category when its group is unavailable in the combined page', async () => {
    const { app, page } = await mountTasks({
      combined: true,
      start: '/settings/network#unavailable'
    })
    try {
      expect(page.current.value).toBe('network')
      expect(page.scroller.value.scrollTop).toBe(page.sectionTop('network'))
    } finally {
      app.unmount()
    }
  })

  it.each([
    { path: '/tasks/stage-plan', task: 'stage-plan' },
    { path: '/tasks/run-order', task: 'runorder', force: true }
  ])(
    'shows $task after a sidebar shortcut is used during search',
    async ({ path, task, force }) => {
      const { app, page, router } = await mountTasks()
      try {
        page.query.value = 'clue'
        await nextTick()
        expect(page.searching.value).toBe(true)

        await router.push({ path, force })
        await nextTick()

        expect(page.searching.value).toBe(false)
        expect(page.current.value).toBe(task)
        expect(page.scroller.value.scrollTop).toBe(page.sectionTop(task))
      } finally {
        app.unmount()
      }
    }
  )

  it('clears search after following a settings result and reopens the task stream on return', async () => {
    const { app, page, router } = await mountTasks()
    try {
      page.query.value = '代理'
      const result = page.otherMatches.value.find((item) => item.id === 'network#proxy')
      await router.push(result.to)
      expect(router.currentRoute.value.fullPath).toBe('/settings/network#proxy')
      await router.push('/tasks/mail')
      await nextTick()

      expect(page.searching.value).toBe(false)
      expect(page.current.value).toBe('mail')
      expect(page.scroller.value.scrollTop).toBe(page.sectionTop('mail'))
    } finally {
      app.unmount()
    }
  })

  it('resumes address and highlight updates after a user interrupts a task reveal', async () => {
    vi.useFakeTimers()
    const frames = new Map()
    let nextId = 0
    vi.stubGlobal('requestAnimationFrame', (callback) => {
      const id = ++nextId
      frames.set(id, callback)
      return id
    })
    vi.stubGlobal('cancelAnimationFrame', (id) => frames.delete(id))
    const { app, page, router } = await mountTasks()
    try {
      await router.push('/tasks/stage-plan')
      await nextTick()
      expect(page.current.value).toBe('stage-plan')
      expect(frames.size).toBe(1)

      page.pageScroll.interrupt()
      page.scroller.value.scrollTop = page.sectionTop('mail')
      page.onScroll()
      for (const callback of [...frames.values()]) callback(performance.now())
      await vi.advanceTimersByTimeAsync(220)

      expect(page.current.value).toBe('mail')
      expect(router.currentRoute.value.path).toBe('/tasks/mail')
    } finally {
      app.unmount()
    }
  })

  it('shows the task at its address beside a navigation with every switch', async () => {
    const html = await render('/tasks/recruit', {
      recruit_enable: true,
      trust_rotation_enable: false,
      recruitment_permit: 12,
      recruit_gap: 4
    })
    // 左侧按导航的顺序把每项任务排成相连的一页页，只有地址指明的任务先挂载编辑器；
    // 右侧导航列出每项任务、一行说明和它的开关，并标出当前任务。
    const nav = [...html.matchAll(/data-task-nav="([^"]+)"/g)].map((match) => match[1])
    const pages = [...html.matchAll(/data-task-page="([^"]+)"/g)].map((match) => match[1])
    expect(pages).toEqual(nav)
    expect(nav.slice().sort()).toEqual(configurationTasks.map((task) => task.id).sort())
    expect(pagePart(html, 'recruit')).toMatch(
      /<h2[^>]*class="task-page-title"[^>]*>\s*公开招募\s*<\/h2>/
    )
    expect(html).toMatch(/task-nav-row--active[^>]*data-task-nav="recruit"/)
    expect(navRow(html, 'recruit')).toContain('三星阈值 12 张')
    expect(navRow(html, 'recruit')).toContain('aria-label="启用公开招募" data-checked="true"')
    expect(navRow(html, 'trust')).toContain('aria-label="启用自动切换信赖" data-checked="false"')
    expect(navRow(html, 'runorder')).toContain('随排班')
    const navSwitches = taskSwitches(navigationPart(html))
    expect(navSwitches).toHaveLength(configurationTasks.length - 2)
    expect(new Set(navSwitches).size).toBe(navSwitches.length)
    expect(titleSwitches(contentPart(html))).toEqual(navSwitches)
    expect(taskSwitches(contentPart(html))).toEqual([])
    expect(titleSwitches(pagePart(html, 'recruit'))).toEqual(['启用公开招募'])
    expect(pagePart(html, 'recruit')).toContain('data-task-state="on"')
    expect(pagePart(html, 'recruit')).toContain('三星招募阈值')
    // 其他任务的编辑器在接近可见区域时才挂载。
    expect(html).not.toContain('用完理智药的日期')
    expect(html).toContain('每 4 小时')
    expect(html).toContain('由 Mower 执行')
    expect(html).toContain('href="/settings"')
    for (const label of ['界面缩放', '软件更新', '截图保存时间', '邮件提醒', '检测实例']) {
      expect(html).not.toContain(label)
    }
  })

  it('lists tasks in the order saved in gui.yml, in the navigation and the pages alike', async () => {
    const html = await render(
      '/tasks/recruit',
      {},
      {
        gui: { taskNavigationOrder: { groups: ['periodic'], entries: ['recruit'] } }
      }
    )
    const nav = [...html.matchAll(/data-task-nav="([^"]+)"/g)].map((match) => match[1])
    const pages = [...html.matchAll(/data-task-page="([^"]+)"/g)].map((match) => match[1])
    expect(pages).toEqual(nav)
    expect(nav.slice(0, 2)).toEqual(['recruit', 'stage-plan'])
    expect(nav.slice().sort()).toEqual(configurationTasks.map((task) => task.id).sort())
    // 导航上方可以调整顺序，导航左边缘可以拖动调整宽度。
    const aside = navigationPart(html)
    expect(aside).toContain('aria-label="调整任务顺序"')
    expect(aside).toMatch(/role="separator"[^>]*aria-label="调整导航宽度"/)
    expect(html).not.toContain('task-config--combined')
  })

  it('continues from the last task into the settings when the two pages are combined', async () => {
    const html = await render('/tasks/recruit', {}, { gui: { configurationLayout: 'combined' } })
    expect(html).toContain('task-config--combined')
    // 任务之后是“设置”这一部分，设置的各个分类按导航的顺序排在后面，接近可见区域时才加载。
    const lastTask = html.lastIndexOf('data-task-page=')
    const firstSetting = html.indexOf('data-settings-section=')
    expect(firstSetting).toBeGreaterThan(lastTask)
    const settings = [...html.matchAll(/data-settings-section="([^"]+)"/g)].map((match) => match[1])
    expect(settings[0]).toBe('device')
    expect(settings).toHaveLength(10)
    expect(html).not.toContain('检测实例')
    // 导航先列出任务，再列出设置分类；调整顺序的窗口同时调整这两部分。
    const aside = navigationPart(html)
    expect(aside.indexOf('data-settings-nav="device"')).toBeGreaterThan(
      aside.lastIndexOf('data-task-nav=')
    )
    expect(aside).toContain('aria-label="调整任务与设置分类的顺序"')
    const separate = await render('/tasks/recruit')
    expect(separate).not.toContain('data-settings-section=')
    expect(separate).not.toContain('task-config--combined')
  })

  it('returns to the task and the place in it that were viewed last time', async () => {
    const setItem = vi.fn()
    vi.stubGlobal('localStorage', {
      getItem: (key) =>
        key === 'mower-configuration-position' ? JSON.stringify({ id: 'mail', offset: 120 }) : null,
      setItem,
      removeItem: vi.fn()
    })
    const { app, page, router } = await mountTasks({ start: '/tasks' })
    try {
      expect(page.current.value).toBe('mail')
      expect(page.scroller.value.scrollTop).toBe(page.sectionTop('mail') + 120)
      await vi.waitFor(() => expect(router.currentRoute.value.path).toBe('/tasks/mail'))
      // 停下滚动后记下当前项和在这一项中滚到的位置。
      page.current.value = 'clue'
      page.scroller.value.scrollTop = page.sectionTop('clue') + 50
      page.writePosition()
      expect(setItem).toHaveBeenLastCalledWith(
        'mower-configuration-position',
        JSON.stringify({ id: 'clue', offset: 50 })
      )
    } finally {
      app.unmount()
    }
  })

  it('offers a way back to the tasks while the combined page shows settings', async () => {
    const html = await render(
      '/settings/network',
      {},
      {
        gui: { configurationLayout: 'combined' },
        page: TaskConfigPage
      }
    )
    const aside = navigationPart(html)
    expect(aside).toMatch(/<button[^>]*aria-label="任务配置"/)
    expect(aside).not.toMatch(/<a[^>]*aria-label="设置"/)
    const tasks = await render('/tasks/recruit', {}, { gui: { configurationLayout: 'combined' } })
    expect(navigationPart(tasks)).toMatch(/<a[^>]*aria-label="设置"[^>]*href="\/settings"/)
  })

  it('follows the address between tasks and settings on the combined page', async () => {
    vi.useFakeTimers()
    const frames = new Map()
    let nextId = 0
    vi.stubGlobal('requestAnimationFrame', (callback) => {
      const id = ++nextId
      frames.set(id, callback)
      return id
    })
    vi.stubGlobal('cancelAnimationFrame', (id) => frames.delete(id))
    const { app, page, router } = await mountTasks({ combined: true })
    try {
      // 侧栏快捷入口或搜索结果打开设置分类时，在同一页中滚到那个分类。
      await router.push('/settings/network')
      await nextTick()
      expect(page.current.value).toBe('network')
      expect(page.mounted.value).toContain('network')

      // 从设置滚回任务，地址跟着换成任务的地址。
      page.pageScroll.interrupt()
      page.scroller.value.scrollTop = page.sectionTop('mail') + 100
      page.onScroll()
      for (const callback of [...frames.values()]) callback(performance.now())
      await vi.advanceTimersByTimeAsync(220)
      expect(page.current.value).toBe('mail')
      expect(router.currentRoute.value.path).toBe('/tasks/mail')

      // 再滚进设置，地址换成设置分类的地址，页面不会切换。
      page.scroller.value.scrollTop = page.sectionTop('accounts') + 100
      page.onScroll()
      for (const callback of [...frames.values()]) callback(performance.now())
      await vi.advanceTimersByTimeAsync(220)
      expect(page.current.value).toBe('accounts')
      expect(router.currentRoute.value.path).toBe('/settings/accounts')

      // /settings 没有指明分类时打开上次查看的分类。
      await router.push('/settings')
      await vi.waitFor(() => expect(router.currentRoute.value.path).toBe('/settings/accounts'))
    } finally {
      app.unmount()
    }
  })

  it('states a task that is off beside its title', async () => {
    const html = await render('/tasks/trust', { trust_rotation_enable: false })
    const page = pagePart(html, 'trust')
    expect(page).toContain('data-task-state="off"')
    expect(page).toContain('未启用')
    expect(page).toContain('aria-label="启用自动切换信赖" aria-checked="false"')
  })

  it('shows MAA rewards enabled in the title and navigation when one reward is selected', async () => {
    const rewards = Object.fromEntries(maaRewardFields.map((key) => [key, key === 'maa_mail']))
    const html = await render('/tasks/maa-rewards', rewards)
    const title = pagePart(html, 'rewards')
    expect(titleSwitches(title)).toEqual(['启用MAA 领取奖励'])
    expect(title).toContain('aria-label="启用MAA 领取奖励" aria-checked="true"')
    expect(title).not.toContain('aria-describedby="task-page-status-rewards"')
    expect(navRow(html, 'rewards')).toContain('aria-label="启用MAA 领取奖励" data-checked="true"')
  })

  it('describes the attention state on an enabled task title switch', async () => {
    const html = await render('/tasks/maa-rewards', { maa_path: '', maa_mail: true })
    const page = pagePart(html, 'rewards')
    const toggle = page.match(/<button[^>]*role="switch"[^>]*>/)?.[0]
    expect(toggle).toContain('aria-label="启用MAA 领取奖励" aria-checked="true"')
    expect(toggle).toContain('aria-describedby="task-page-status-rewards"')
    expect(page).toMatch(/<span id="task-page-status-rewards"[^>]*>需要处理<\/span>/)
  })

  it('explains why mastery cannot be enabled without automatic crafting', async () => {
    const html = await render('/tasks/mastery', { enable_crafting: false, enable_mastery: false })
    const toggle = pagePart(html, 'training').match(/<button[^>]*role="switch"[^>]*>/)?.[0]
    expect(toggle).toContain('aria-checked="false"')
    expect(toggle).toContain('disabled')
    expect(toggle).toContain('data-tip="需先在养成规划中开启自动合成"')
    expect(toggle).toContain('aria-description="需先在养成规划中开启自动合成"')
  })

  // 首次加载长任务编辑器较慢，与下面读取长任务开关的测试一样放宽时间限制。
  it(
    'keeps narrow task selection, search and settings controls above the scroller',
    {
      timeout: 20000
    },
    async () => {
      const html = await render('/tasks/long')
      const toolbar = html
        .split('class="task-config-narrow"')[1]
        .split('class="task-config-main"')[0]
      expect(toolbar).toContain('aria-label="选择任务"')
      expect(toolbar).toContain('role="search"')
      expect(toolbar).toMatch(/<a[^>]*aria-label="设置"[^>]*href="\/settings"/)
      expect(toolbar).not.toContain('data-task-page=')
    }
  )

  it('states how tasks without a switch run', async () => {
    const html = await render('/tasks/run-order')
    expect(pagePart(html, 'runorder')).toContain('data-task-state="fixed"')
    expect(pagePart(html, 'runorder')).toContain('随排班')
    expect(taskSwitches(html)).not.toContain('启用跑单')
    expect(taskSwitches(html)).not.toContain('启用加工站合成')
    expect(titleSwitches(pagePart(html, 'runorder'))).toEqual([])
    expect(titleSwitches(pagePart(html, 'workshop'))).toEqual([])
  })

  it('opens the task viewed last when the address names no task', async () => {
    await render('/tasks')
    // 第一次打开时从导航中排在最前的任务开始，不再直接跳到中间的刷理智。
    await vi.waitFor(() => expect(currentRouter.currentRoute.value.path).toBe('/tasks/run-order'))
  })

  it('points tasks configured elsewhere to the page that holds them', async () => {
    const rescue = await render('/tasks/rescue')
    expect(rescue).toContain('打开救急排班')
    expect(rescue).toContain('href="/rescue-plan-editor"')
    const report = await render('/tasks/report')
    expect(report).toContain('href="/record/report"')
    expect(report).toContain('href="/settings/data#income"')
  })

  // 这两项首次加载长任务和基建编辑器，较慢的环境需要更长的时间限制。
  it('reads the numeric long task switch as enabled or not', { timeout: 20000 }, async () => {
    for (const [value, state] of [
      [0, 'off'],
      [1, 'on']
    ]) {
      const html = await render('/tasks/long', { maa_rg_enable: value })
      expect(pagePart(html, 'long')).toContain(`data-task-state="${state}"`)
      expect(store.maa_rg_enable).toBe(value)
    }
  })

  it(
    'keeps drone controls in the plan editor rather than any base task',
    { timeout: 20000 },
    async () => {
      for (const path of ['/tasks/rescue', '/tasks/run-order', '/tasks/workshop']) {
        const html = await render(path, { drone_count_limit: 20 })
        for (const label of ['无人机使用房间', '无人机使用阈值', '无人机加速间隔']) {
          expect(html).not.toContain(label)
        }
      }
      expect(store.drone_count_limit).toBe(20)
    }
  )

  it('asks a directly launched instance to connect a device before tasks can run', async () => {
    const html = await render('/tasks', { device_profile: null })
    expect(html).toContain('未选择模拟器或设备，无法执行任务。')
    expect(html).toContain('href="/settings/device#target"')
    const managed = await render('/tasks', { device_profile: null, manager_owned_device: true })
    expect(managed).not.toContain('未选择模拟器或设备')
  })
})

describe('settings page', () => {
  it.each([
    ['/settings', 'maa_auto_check_update'],
    ['/settings/run', 'maa_resource_auto_check_update']
  ])(
    'loads the MAA category for enabled MAA checks at %s before it is scrolled into view',
    async (path, preference) => {
      vi.useFakeTimers()
      Object.assign(window, { setTimeout, clearTimeout })
      const html = await render(path, { [preference]: true })
      expect(settingsPart(html, 'maa')).toContain('id="maa-update"')
      expect(html.match(/id="maa-update"/g)).toHaveLength(1)
      // 其他尚未接近可见区域的分类只有标题和占位。
      expect(settingsPart(html, 'mower-data')).toContain('正在加载设置')
    }
  )

  it('defers MAA updates outside the category when maintenance is disallowed', async () => {
    const html = await render(
      '/settings',
      { maa_auto_check_update: true },
      { updatesEnabled: false }
    )
    expect(html).not.toContain('id="maa-update"')
  })

  it('opens on the settings themselves, with every category listed beside them', async () => {
    const html = await render('/settings')
    // 所有分类按导航的顺序上下相连；打开就显示第一个分类连接与启动中的设置，
    // 其他分类接近可见区域时才加载。
    const pages = [...html.matchAll(/data-settings-section="([^"]+)"/g)].map((match) => match[1])
    const nav = [...html.matchAll(/data-settings-nav="([^"]+)"/g)].map((match) => match[1])
    expect(pages).toEqual(nav)
    expect(nav).toEqual([
      'device',
      'maa',
      'intervals',
      'mower-notifications',
      'accounts',
      'network',
      'mower-interface',
      'mower-updates',
      'mower-data',
      'runtime'
    ])
    expect(settingsPart(html, 'device')).toContain('检测实例')
    expect(html).not.toContain('界面缩放')
    expect(html).toMatch(/settings-nav-row--active[^>]*data-settings-nav="device"/)
    // 导航按用途分组，每一行写出这个分类现在的状态，例如已绑定的模拟器和执行间隔。
    for (const group of ['连接与运行', '通知与外部服务', '界面与维护']) {
      expect(settingsNavigation(html)).toContain(group)
    }
    expect(settingsNavRow(html, 'device')).toContain('data-tone="ok"')
    expect(settingsNavRow(html, 'device')).toContain('MuMu 12')
    expect(settingsNavRow(html, 'intervals')).toContain('日常任务间隔 3 小时')
    expect(html).not.toContain('settings-nav-description--issue')
    expect(html).not.toContain('data-settings-card=')
    expect(html).not.toContain('data-settings-tab=')
    expect(taskSwitches(html)).toEqual([])
    expect(settingsNavigation(html)).toMatch(/<a[^>]*aria-label="任务配置"[^>]*href="\/tasks"/)
  })

  it('opens the category viewed last when the address names no category', async () => {
    await render('/settings')
    await vi.waitFor(() => expect(currentRouter.currentRoute.value.path).toBe('/settings/device'))
  })

  it('lists categories in the order saved in gui.yml', async () => {
    const html = await render(
      '/settings/run',
      {},
      {
        gui: { settingsNavigationOrder: { groups: ['app'], entries: ['runtime'] } }
      }
    )
    const pages = [...html.matchAll(/data-settings-section="([^"]+)"/g)].map((match) => match[1])
    const nav = [...html.matchAll(/data-settings-nav="([^"]+)"/g)].map((match) => match[1])
    expect(pages).toEqual(nav)
    expect(nav.slice(0, 4)).toEqual(['runtime', 'mower-interface', 'mower-updates', 'mower-data'])
    const aside = settingsNavigation(html)
    expect(aside).toContain('aria-label="调整设置分类顺序"')
    expect(aside).toMatch(/role="separator"[^>]*aria-label="调整导航宽度"/)
  })

  it('marks in the navigation what keeps tasks from running', async () => {
    const html = await render('/settings/run', { device_profile: null })
    const device = settingsNavRow(html, 'device')
    expect(device).toContain('data-tone="attention"')
    expect(device).toContain('settings-nav-description--issue')
    expect(device).toContain('未选择模拟器或设备')
    // 指针停在这一行上时显示问题的完整说明。
    expect(device).toContain('data-tip="连接与启动：未选择模拟器或设备，无法执行任务。"')
    expect(settingsNavRow(html, 'intervals')).not.toContain('settings-nav-description--issue')
  })

  it('keeps narrow category selection, search and the task link above the scroller', async () => {
    const html = await render('/settings/network')
    const toolbar = html
      .split('class="settings-config-narrow"')[1]
      .split('class="settings-config-main"')[0]
    expect(toolbar).toContain('aria-label="选择设置分类"')
    expect(toolbar).toContain('role="search"')
    expect(toolbar).toMatch(/<a[^>]*aria-label="任务配置"[^>]*href="\/tasks"/)
    expect(toolbar).not.toContain('data-settings-section=')
  })

  it('scrolls to the category at its address and then follows the category in view', async () => {
    vi.useFakeTimers()
    const frames = new Map()
    let nextId = 0
    vi.stubGlobal('requestAnimationFrame', (callback) => {
      const id = ++nextId
      frames.set(id, callback)
      return id
    })
    vi.stubGlobal('cancelAnimationFrame', (id) => frames.delete(id))
    const { app, page, router } = await mountSettings('/settings/device')
    try {
      await router.push('/settings/network')
      await nextTick()
      expect(page.current.value).toBe('network')
      expect(page.mounted.value).toContain('network')

      page.pageScroll.interrupt()
      page.scroller.value.scrollTop = page.pageTop('accounts') + 200
      page.onScroll()
      for (const callback of [...frames.values()]) callback(performance.now())
      await vi.advanceTimersByTimeAsync(220)

      expect(page.current.value).toBe('accounts')
      expect(router.currentRoute.value.path).toBe('/settings/accounts')
    } finally {
      app.unmount()
    }
  })

  it('loads only the category of a named group instead of every category above it', async () => {
    const { app, page, router } = await mountSettings('/settings/device')
    try {
      await router.push('/settings/data#income')
      await nextTick()
      expect(page.current.value).toBe('mower-data')
      expect(page.mounted.value).toEqual(['device', 'mower-data'])
    } finally {
      app.unmount()
    }
  })

  it('opens the requested category when its group is unavailable', async () => {
    const { app, page } = await mountSettings('/settings/network#unavailable')
    try {
      expect(page.current.value).toBe('network')
      expect(page.scroller.value.scrollTop).toBe(page.pageTop('network'))
    } finally {
      app.unmount()
    }
  })

  it('keeps the zoom handle accessible when its row description is removed', async () => {
    let update
    const page = {
      setup(props, context) {
        update = InterfaceSection.setup(props, context).vScaleHandle
        return () => null
      }
    }
    await render('/settings/interface', { webview: { scale: 1.25 } }, { page })
    const attributes = new Map()
    const handle = {
      setAttribute: (name, value) => attributes.set(name, String(value)),
      removeAttribute: (name) => attributes.delete(name)
    }
    const control = { querySelector: () => handle }
    update(control, { value: 'zoom-description' })
    expect(attributes.get('aria-describedby')).toBe('zoom-description')
    update(control, { value: undefined })
    expect(attributes.has('aria-describedby')).toBe(false)
    expect(attributes.get('aria-label')).toBe('界面缩放')
    expect(attributes.get('aria-valuetext')).toBe('125%')
  })

  it('shows Mower preferences only in their own categories', async () => {
    const appearance = await render('/settings/interface')
    expect(appearance).toContain('data-settings-section="mower-interface"')
    expect(appearance).toContain('界面缩放')
    // 任务配置与设置是否合为一页与平滑滚动放在一起，默认分开。
    expect(appearance).toContain('aria-label="任务配置与设置合为一页" data-checked="false"')
    expect(appearance).toContain('版本水印')
    expect(appearance).toContain('运行日志背景图')
    expect(appearance).toContain('使用托盘图标')
    expect(appearance).not.toContain('截图保存时间')
    // 显示主题和任务列表显示用带缩略预览的选择，软件版本显示仍是分段按钮，下方有实时预览。
    expect(state.segmented).toEqual(expect.arrayContaining(['软件版本显示']))
    expect(appearance).toMatch(/role="radiogroup"[^>]*aria-label="显示主题"/)
    expect(appearance).toMatch(/role="radiogroup"[^>]*aria-label="任务列表显示"/)
    expect(appearance).toContain('theme-preview--dark')
    expect(appearance).toContain('queue-preview-avatar')
    expect(appearance).toMatch(/settings-nav-row--active[^>]*data-settings-nav="mower-interface"/)

    const data = await render('/settings/data')
    expect(data).toContain('截图保存时间')
    expect(data).toContain('仓库历史')
    expect(data).toContain('完整备份与恢复')
    expect(data).not.toContain('界面缩放')

    const run = await render('/settings/run')
    for (const label of [
      '启动后自动开始任务',
      '日常任务间隔',
      '任务结束后',
      '重置运行缓存',
      '关闭当前实例'
    ]) {
      expect(run).toContain(label)
    }
  })

  it('explains settings that the instance manager owns instead of hiding the category', async () => {
    const html = await render('/settings/device', { manager_owned_device: true })
    expect(html).toContain('此实例由多开管理器启动，设备连接在管理器中设置。')
    expect(html).not.toContain('检测实例')
    expect(html).not.toContain('测试已配置连接')
    expect(html).not.toContain('启动游戏')
    const run = await render('/settings/run', { manager_owned_device: true })
    expect(run).toContain('日常任务间隔')
    expect(run).toContain('自动启动任务和空闲操作由多开管理器统一设置。')
    expect(run).not.toContain('打开 Mower 后不用点击')
    expect(run).not.toContain('任务结束后')
  })

  it('keeps MAA downloads and updates in the MAA category', async () => {
    const maa = await render('/settings/maa')
    expect(maa).toContain('MAA 位置与连接')
    expect(maa).toContain('id="maa-update"')
    expect(maa.indexOf('MAA 位置与连接')).toBeLessThan(maa.indexOf('id="maa-update"'))
    const updates = await render('/settings/updates')
    expect(updates).toContain('id="resource-update"')
    expect(updates).not.toContain('id="maa-update"')
  })

  it.each([false, null])('keeps update controls hidden with permission %s', async (permission) => {
    const html = await render('/settings/updates', {}, { updatesEnabled: permission })
    expect(html).toContain('当前运行方式不支持更新 Mower。')
    expect(html).not.toContain('软件更新')
    expect(html).not.toContain('资源更新')
    expect(axios.post).not.toHaveBeenCalled()
  })

  it('leaves desktop window settings out of the Android application', async () => {
    const overview = await render('/settings', { runtime_platform: 'android' })
    expect(overview).toContain('设备连接由 Android 应用管理')
    const appearance = await render('/settings/interface', { runtime_platform: 'android' })
    expect(appearance).not.toContain('id="window"')
    expect(appearance).not.toContain('使用托盘图标')
    expect(appearance).not.toContain('显示主题')
    expect(appearance).toContain('界面缩放')
  })
})
