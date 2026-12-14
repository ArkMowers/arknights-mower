import { readFileSync } from 'node:fs'
import { parse } from '@vue/compiler-sfc'
import { renderToString } from '@vue/server-renderer'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import {
  compile,
  createRenderer,
  createSSRApp,
  h,
  KeepAlive,
  nextTick,
  ref,
  ssrContextKey
} from 'vue'
import { createPinia } from 'pinia'
import axios from 'axios'
import { useConfigStore } from '@/stores/config'
import { useMowerStore } from '@/stores/mower'
import LongTaskWeek from './LongTaskWeek.vue'
import LongTasks from './LongTasks.vue'
import LongTaskParameters from './LongTaskParameters.vue'

const state = vi.hoisted(() => ({
  updateEnabled: null,
  pickers: {},
  checks: {},
  days: {},
  buttons: {},
  selects: {},
  week: null
}))

vi.mock('naive-ui', async (original) => {
  const library = await original()
  const { h } = await import('vue')
  const container = {
    setup(_, { slots }) {
      return () => h('div', [slots.header?.(), slots.label?.(), slots.default?.()])
    }
  }
  return {
    ...library,
    ...Object.fromEntries(
      ['NCard', 'NForm', 'NFormItem', 'NTabs'].map((name) => [name, container])
    ),
    NTabPane: {
      props: ['tab'],
      setup(props, { slots }) {
        return () => h('section', [h('h3', props.tab), slots.default?.()])
      }
    },
    NSelect: {
      setup(_, { attrs }) {
        state.selects[attrs['aria-label']] = attrs
        return () => h('select', { 'aria-label': attrs['aria-label'] })
      }
    },
    NCheckbox: {
      inheritAttrs: false,
      setup(_, { attrs, slots }) {
        state.checks[attrs['aria-label']] = attrs
        return () => h(library.NCheckbox, attrs, slots)
      }
    },
    NButton: {
      inheritAttrs: false,
      setup(_, { attrs, slots }) {
        state.buttons[attrs['aria-label']] = attrs
        return () => h(library.NButton, attrs, slots)
      }
    },
    NTimePicker: {
      setup(_, { attrs }) {
        state.pickers[attrs['aria-label']] = attrs['onUpdate:formattedValue']
        return () => h('input', { value: attrs['formatted-value'] })
      }
    },
    NSwitch: {
      inheritAttrs: false,
      setup(_, { attrs }) {
        state.updateEnabled = attrs['onUpdate:value']
        return () => h(library.NSwitch, attrs)
      }
    }
  }
})
vi.mock('./HelpText.vue', () => ({ default: { render: () => null } }))
vi.mock('./LongTaskWeek.vue', async (original) => {
  const { default: week } = await original()
  const chart = clientComponent(week, './LongTaskWeek.vue')
  const { h } = await import('vue')
  return {
    default: {
      inheritAttrs: false,
      setup(_, { attrs }) {
        state.week = attrs
        return () => h(chart, attrs)
      }
    }
  }
})
vi.mock('./WeekdayToggle.vue', async (original) => {
  const { default: toggle } = await original()
  const { h } = await import('vue')
  return {
    default: {
      inheritAttrs: false,
      setup(_, { attrs, slots }) {
        state.days[attrs.label] = attrs
        return () => h(toggle, attrs, slots)
      }
    }
  }
})

let store
let mower
let mounted

beforeEach(() => {
  state.updateEnabled = null
  state.pickers = {}
  state.checks = {}
  state.days = {}
  state.buttons = {}
  state.selects = {}
  state.week = null
})

afterEach(() => {
  mounted?.unmount()
  mounted = undefined
  store?.$dispose()
  mower?.$dispose()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

function initLongTasks(app, value, overrides) {
  app.use(createPinia())
  app.provide('loaded', ref(false))
  app.provide('mobile', ref(false))
  store = app.runWithContext(() => useConfigStore())
  // 已设置 MAA 目录，任务详情不显示前往 MAA 设置的提示。
  Object.assign(store, {
    maa_rg_enable: value,
    maa_long_task_type: '',
    maa_path: 'D:/MAA',
    ...overrides
  })
}

async function renderLongTasks(value, overrides = {}, component = LongTasks, props = {}, status) {
  const app = createSSRApp(component, props)
  initLongTasks(app, value, overrides)
  if (status) {
    vi.spyOn(axios, 'get').mockResolvedValue({ data: { status: 'stopped', ...status } })
    mower = app.runWithContext(() => useMowerStore())
    await mower.get_running()
  }
  return renderToString(app)
}

it('leaves the enable switch to the task panel and keeps the saved numeric value', async () => {
  const html = await renderLongTasks(1)
  expect(html).not.toContain('role="switch"')
  expect(store.maa_rg_enable).toBe(1)
})

it('draws the week from the saved windows and marks the default task in the legend', async () => {
  const html = await renderLongTasks(true, {
    maa_long_task_type: 'rogue',
    maa_long_task_weekly_windows: [
      { start: '22:00', end: '2:00', weekdays: [0] },
      { start: '9:00', end: '11:00', weekdays: [2], task_type: 'garrison' }
    ]
  })
  expect(html).toContain('周一：22:00–24:00 集成战略 (MAA)')
  expect(html).toContain('周二：0:00–2:00 集成战略 (MAA)')
  expect(html).toContain('周三：9:00–11:00 卫戍协议 · 个人极速模拟')
  expect(html).toContain('周四：不运行')
  expect(html).toContain('long-task-legend')
})

it('marks the host weekday and time supplied by the status response', async () => {
  const html = await renderLongTasks(
    true,
    {},
    LongTasks,
    {},
    {
      host_clock: { weekday: 2, minute_of_day: 17 }
    }
  )
  expect(state.week.today).toBe(2)
  expect(state.week.now).toBe(17)
  expect(html).toContain('title="现在 0:17"')
})

it('omits the time marker when the instance does not report its clock', async () => {
  const html = await renderLongTasks(true, {}, LongTasks, {}, {})
  expect(state.week.today).toBeNull()
  expect(html).not.toContain('long-task-week-now')
})

it.each([0, 12])('shows the configured level farming limit of %i matches', async (match_limit) => {
  const html = await renderLongTasks(
    true,
    { garrison: { mode: 'matches', match_limit, target_wins: 3, run_id: '' } },
    LongTaskParameters,
    { taskType: 'garrison' }
  )
  expect(html).toContain('刷取局数')
  expect(html).toContain('重新计数并继续')
  expect(store.garrison.match_limit).toBe(match_limit)
})

it.each([
  [undefined, 60],
  [180, 180]
])('shows the Garrison transition timeout %s as %i seconds', async (saved, expected) => {
  const html = await renderLongTasks(
    true,
    { garrison: { mode: 'medals', target_wins: 3, transition_timeout_seconds: saved } },
    LongTaskParameters,
    { taskType: 'garrison' }
  )
  expect(html).toContain('aria-label="卫戍协议过场等待上限（秒）"')
  expect(html).toContain(`value="${expected}"`)
})

it('shows the former daily windows for all seven days until the first weekly edit', async () => {
  const html = await renderLongTasks(true, {
    maa_rg_sleep_max: '08:05',
    maa_rg_sleep_min: '11:00',
    maa_long_task_extra_windows: [{ start: '22:00', end: '2:00' }]
  })
  expect(html).toContain('第1段开始时间')
  expect(
    [...html.matchAll(/aria-label="第1段周."[^>]*>([\s\S]*?)<\/button>/g)].map((m) =>
      m[1].replace(/<!--[\s\S]*?-->/g, '').trim()
    )
  ).toEqual(['一', '二', '三', '四', '五', '六', '日'])
  expect(html.indexOf('aria-label="第1段周一"')).toBeLessThan(
    html.indexOf('aria-label="第1段周日"')
  )
  expect(store.maa_long_task_weekly_windows).toBeNull()
  // 时间选择器按 H:mm 严格解析，带前导零的 08:05 去掉前导零后才能显示。
  expect(html).toContain('value="8:05"')
  expect(state.days['第1段周日'].selected).toBe(true)
  expect(state.days['第2段周六'].selected).toBe(true)
  expect(html).toContain('aria-pressed="true" aria-label="第1段周日"')

  state.days['第1段周日'].onToggle()
  expect(store.maa_long_task_weekly_windows[0]).toEqual({
    start: '08:05',
    end: '11:00',
    weekdays: [0, 1, 2, 3, 4, 5]
  })
  state.pickers['第2段停止时间']('3:00')

  expect(store.maa_long_task_weekly_windows).toEqual([
    { start: '08:05', end: '11:00', weekdays: [0, 1, 2, 3, 4, 5] },
    { start: '22:00', end: '3:00', weekdays: [0, 1, 2, 3, 4, 5, 6] }
  ])
})

it('allows overlapping selections and adds new rows without enabling time', async () => {
  await renderLongTasks(true, {
    maa_long_task_weekly_windows: [
      { start: '8:00', end: '12:00', weekdays: [0] },
      { start: '10:00', end: '13:00', weekdays: [] }
    ]
  })
  state.days['第2段周一'].onToggle()
  expect(store.maa_long_task_weekly_windows.map((row) => row.weekdays)).toEqual([[0], [0]])
  state.checks['第2段每天执行']['onUpdate:checked'](true)
  expect(store.maa_long_task_weekly_windows[1].weekdays).toEqual([0, 1, 2, 3, 4, 5, 6])
  state.buttons['添加执行时段'].onClick()
  expect(store.maa_long_task_weekly_windows[2].weekdays).toEqual([])
  expect(state.buttons['删除第1段'].type).toBe('error')
  expect(state.buttons['删除第1段'].size).toBe(state.buttons['添加执行时段'].size)
  expect(state.buttons['删除第1段'].round).toBe(state.buttons['添加执行时段'].round)
  state.buttons['删除第1段'].onClick()
  expect(store.maa_long_task_weekly_windows[0]).toMatchObject({ start: '10:00', end: '13:00' })
})

it('keeps a cleared week empty on render', async () => {
  const html = await renderLongTasks(true, { maa_long_task_weekly_windows: [] })
  expect(html).toContain('未选执行时段')
  expect(html).not.toContain('第1段开始时间')
  expect(store.maa_long_task_weekly_windows).toEqual([])
})

it('keeps parameters visible and prevents conflicting task edits from reaching the store', async () => {
  const html = await renderLongTasks(true, {
    maa_long_task_type: 'rogue',
    maa_long_task_weekly_windows: [
      { start: '22:00', end: '02:00', weekdays: [6] },
      { start: '01:00', end: '04:00', weekdays: [0] }
    ]
  })
  expect(html).toContain('任务配置')
  expect(state.selects['配置类型'].value).toBe('rogue')
  expect(state.selects['第1段任务类型'].value).toBe('default')

  state.selects['第2段任务类型']['onUpdate:value']('sss')
  expect(store.maa_long_task_weekly_windows[1].task_type).toBeUndefined()
  state.pickers['第2段开始时间']('02:00')
  expect(store.maa_long_task_weekly_windows[1]).toMatchObject({
    start: '02:00',
    task_type: 'sss'
  })
  expect(store.maa_long_task_type).toBe('rogue')
})

it('summarizes multiple conflicts and keeps each time and affected row available', async () => {
  const html = await renderLongTasks(true, {
    maa_long_task_type: 'rogue',
    maa_long_task_weekly_windows: [
      { start: '08:00', end: '12:00', weekdays: [0, 2] },
      { start: '10:00', end: '11:00', weekdays: [0, 2], task_type: 'sss' }
    ]
  })
  expect(html).toContain('有 2 处时段冲突')
  expect(html).toContain('查看冲突时段')
  expect(html).toContain('周一 10:00 至 11:00，第1段「集成战略 (MAA)」与第2段「保全派驻 (MAA)」')
  expect(html).toContain('周三 10:00 至 11:00，第1段「集成战略 (MAA)」与第2段「保全派驻 (MAA)」')
  expect(html.match(/weekday-toggle--selected weekday-toggle--conflict/g)).toHaveLength(4)
})

it('shows the full simulation name and puts the green configuration shortcut before delete', async () => {
  const windows = [{ start: '08:00', end: '10:00', weekdays: [0], task_type: 'garrison' }]
  const html = await renderLongTasks(true, {
    maa_long_task_type: 'rogue',
    maa_long_task_weekly_windows: windows
  })
  for (const label of ['默认任务类型', '配置类型', '第1段任务类型']) {
    const values = state.selects[label].options.map((option) => option.value)
    expect(values.at(-1)).toBe('garrison')
    expect(values).not.toContain('event_rerun')
  }
  expect(state.selects['默认任务类型'].options[0].value).toBe('rogue')
  expect(state.selects['第1段任务类型'].options[0].value).toBe('default')
  expect(state.buttons['配置第1段任务'].type).toBe('primary')
  expect(html.indexOf('配置第1段任务')).toBeLessThan(html.indexOf('删除第1段'))
  state.buttons['配置第1段任务'].onClick()
  expect(store.maa_long_task_type).toBe('rogue')
  expect(store.maa_long_task_weekly_windows).toEqual(windows)
})

it('merges touching windows of one task and marks overlapping tasks in the week', async () => {
  const html = await renderLongTasks(true, {
    maa_long_task_type: 'rogue',
    maa_long_task_weekly_windows: [
      { start: '8:00', end: '10:00', weekdays: [0, 1] },
      { start: '10:00', end: '12:00', weekdays: [0] },
      { start: '11:00', end: '13:00', weekdays: [1], task_type: 'sss' }
    ]
  })
  expect(html).toContain('周一：8:00–12:00 集成战略 (MAA)')
  expect(html).toContain('周二：8:00–10:00 集成战略 (MAA)、11:00–13:00 保全派驻 (MAA)')
  expect(html).not.toContain('long-task-week-block--conflict')
  expect(state.selects['第1段任务类型'].options[0].label).toBe('跟随默认 · 集成战略 (MAA)')

  state.pickers['第3段开始时间']('9:00')
  expect(store.maa_long_task_weekly_windows[2].start).toBe('11:00')
})

it('saves a window dragged in the week chart only when the drag ends', async () => {
  const windows = [{ start: '8:00', end: '12:00', weekdays: [0, 2] }]
  await renderLongTasks(true, {
    maa_long_task_type: 'rogue',
    maa_long_task_weekly_windows: windows
  })
  // 只由一段组成、不跨天的块两端都能拖动，也能整段移动。
  const [block] = state.week.days[0].blocks
  expect(block.startEdge.row).toBe(0)
  expect(block.endEdge.row).toBe(0)
  expect(block.moveRow).toBe(0)

  state.week.onDrag({ row: 0, mode: 'end', minute: 16 * 60 + 5, piece: block.endEdge.piece })
  expect(store.maa_long_task_weekly_windows[0].end).toBe('12:00')
  // 按 Esc 放弃时不保存。
  state.week.onDragend(false)
  expect(store.maa_long_task_weekly_windows).toEqual(windows)

  state.week.onDrag({ row: 0, mode: 'end', minute: 16 * 60 + 5, piece: block.endEdge.piece })
  state.week.onDragend(true)
  expect(store.maa_long_task_weekly_windows[0]).toEqual({
    start: '8:00',
    end: '16:00',
    weekdays: [0, 2]
  })

  state.week.onDrag({ row: 0, mode: 'move', delta: 120 })
  state.week.onDragend(true)
  expect(store.maa_long_task_weekly_windows[0]).toMatchObject({ start: '10:00', end: '18:00' })
})

// Vitest loads SSR render functions. Compile the same templates for pointer and lifecycle tests.
function clientComponent(component, file) {
  const { descriptor } = parse(readFileSync(new URL(file, import.meta.url), 'utf8'))
  return {
    ...component,
    setup: (props, context) => ({ ...component.setup(props, context) }),
    render: compile(descriptor.template.content, { hoistStatic: false })
  }
}

const node = (text = '') => ({ text, children: [] })
const remove = (child) => {
  child.parent?.children.splice(child.parent.children.indexOf(child), 1)
  child.parent = null
}
const setText = (child, text) => (child.text = text)
const renderer = createRenderer({
  createElement: () => node(),
  createText: node,
  createComment: node,
  setText,
  setElementText: setText,
  patchProp: (child, key, _, value) => (child[key] = value),
  parentNode: (child) => child.parent,
  nextSibling: (child) => child.parent?.children[child.parent.children.indexOf(child) + 1],
  insert(child, parent, anchor) {
    remove(child)
    child.parent = parent
    const index = anchor ? parent.children.indexOf(anchor) : parent.children.length
    parent.children.splice(index, 0, child)
  },
  remove
})

const descendants = (root) => [root, ...root.children.flatMap(descendants)]
const clientEditor = clientComponent(LongTasks, './LongTasks.vue')

function mountWeek({
  cached = false,
  width = 480,
  windows = [{ start: '8:00', end: '12:00', weekdays: [0] }]
} = {}) {
  const visible = ref(true)
  const page = () => (visible.value ? h(clientEditor) : null)
  const root = node()
  const events = new EventTarget()
  const addListener = vi.spyOn(events, 'addEventListener')
  const removeListener = vi.spyOn(events, 'removeEventListener')
  vi.stubGlobal('window', events)
  vi.spyOn(axios, 'get').mockResolvedValue({ data: { status: 'stopped' } })
  const app = renderer.createApp({
    render: () => (cached ? h(KeepAlive, null, { default: page }) : page())
  })
  app.component('LongTaskWeek', LongTaskWeek)
  const naiveControls = ['NButton', 'NCheckbox', 'NIcon', 'NSelect', 'NTimePicker']
  const editorControls = [
    'HelpText',
    'LongTaskParameters',
    'SettingsNote',
    'TaskField',
    'TaskFields',
    'WeekdayToggle'
  ]
  const stub = { render: () => null }
  for (const name of [...naiveControls, ...editorControls]) app.component(name, stub)
  app.provide(ssrContextKey, { modules: new Set() })
  initLongTasks(app, true, { maa_long_task_type: 'rogue', maa_long_task_weekly_windows: windows })
  mower = app.runWithContext(() => useMowerStore())
  app.mount(root)
  mounted = app
  const writes = vi.fn()
  store.$subscribe(() => writes(), { flush: 'sync' })

  const findClass = (name) =>
    descendants(root).find((node) => node.class?.split(' ').includes(name))
  function send(event) {
    events.dispatchEvent(event)
    return nextTick()
  }
  return {
    writes,
    visible,
    begin(pointerId, clientX, edge = 'end') {
      findClass(`long-task-week-handle--${edge}`).onPointerdown({
        button: 0,
        clientX,
        pointerId,
        currentTarget: { closest: () => ({ getBoundingClientRect: () => ({ width }) }) },
        preventDefault() {},
        stopPropagation() {}
      })
    },
    pointer: (type, pointerId, clientX) =>
      send(Object.assign(new Event(type), { pointerId, clientX })),
    send,
    expectUnsavedTime(time) {
      expect(writes).not.toHaveBeenCalled()
      expect(findClass('long-task-week-block-time')?.text).toBe(time)
    },
    expectListenersRemoved() {
      expect(addListener).toHaveBeenCalled()
      expect(removeListener.mock.calls).toEqual(expect.arrayContaining(addListener.mock.calls))
    }
  }
}

async function previewDrag(week) {
  week.begin(1, 240)
  await week.pointer('pointermove', 1, 260)
  week.expectUnsavedTime('8:00–13:00')
}

it('extends the window when dragging right from inside its stop handle', async () => {
  const week = mountWeek({
    width: 300,
    windows: [{ start: '0:00', end: '8:00', weekdays: [0, 2] }]
  })
  week.begin(1, 92.5)
  await week.pointer('pointermove', 1, 96.5)
  expect(store.maa_long_task_weekly_windows[0].end).toBe('8:00')
  await week.pointer('pointerup', 1, 96.5)
  expect(store.maa_long_task_weekly_windows[0]).toEqual({
    start: '0:00',
    end: '8:15',
    weekdays: [0, 2]
  })
})

it.each(['pointerup', 'pointercancel'])(
  'keeps the active weekly drag when another pointer moves and sends %s',
  async (ending) => {
    const week = mountWeek()
    await previewDrag(week)
    if (ending === 'pointerup') week.begin(2, 160, 'start')
    for (const type of ['pointermove', ending]) {
      await week.pointer(type, 2, 180)
      week.expectUnsavedTime('8:00–13:00')
    }

    await week.pointer('pointermove', 1, 280)
    week.expectUnsavedTime('8:00–14:00')
    await week.pointer('pointerup', 1, 280)
    expect(week.writes).toHaveBeenCalledTimes(1)
    await week.pointer('pointerup', 1, 280)
    expect(week.writes).toHaveBeenCalledTimes(1)
    expect(store.maa_long_task_weekly_windows).toEqual([
      { start: '8:00', end: '14:00', weekdays: [0] }
    ])
    week.expectListenersRemoved()
  }
)

it.each(['pointercancel', 'Escape', 'deactivation', 'unmount'])(
  'discards the weekly drag after %s',
  async (ending) => {
    const week = mountWeek({ cached: ending === 'deactivation' })
    await previewDrag(week)
    if (ending === 'pointercancel') await week.pointer('pointercancel', 1)
    else if (ending === 'Escape')
      await week.send(Object.assign(new Event('keydown'), { key: 'Escape' }))
    else week.visible.value = false
    await nextTick()
    await week.pointer('pointerup', 1, 260)
    week.visible.value = true
    await nextTick()
    week.expectUnsavedTime('8:00–12:00')
    week.expectListenersRemoved()

    week.begin(2, 240)
    await week.pointer('pointermove', 2, 250)
    await week.pointer('pointerup', 2, 250)
    expect(store.maa_long_task_weekly_windows[0].end).toBe('12:30')
    expect(week.writes).toHaveBeenCalledTimes(1)
  }
)

it('keeps a short window at the beginning of its selected day when resizing against midnight', async () => {
  const windows = [{ start: '0:00', end: '0:10', weekdays: [0] }]
  await renderLongTasks(true, {
    maa_long_task_type: 'ra',
    maa_long_task_weekly_windows: windows
  })
  const [block] = state.week.days[0].blocks

  state.week.onDrag({ row: 0, mode: 'start', minute: 15, piece: block.startEdge.piece })
  state.week.onDragend(true)

  expect(store.maa_long_task_weekly_windows).toEqual(windows)
})
