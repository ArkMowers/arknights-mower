import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { readFileSync } from 'node:fs'
import * as Vue from 'vue'
import { createRenderer, h, markRaw, nextTick, reactive } from 'vue'
import { createPinia, setActivePinia } from 'pinia'
import { compile } from '@vue/compiler-dom'
import { compileScript, parse } from '@vue/compiler-sfc'
import axios from 'axios'
import Depot from './depot.vue'
import { useDepotPreferencesStore } from '@/stores/depotPreferences'
import { DEFAULT_BASELINE_CONFIG, DEFAULT_VIEW_PREFS } from '@/utils/depot_inventory'

const state = vi.hoisted(() => ({ depot: null }))
vi.mock('vue', async (original) => ({
  ...(await original()),
  useSSRContext: () => ({ modules: new Set() })
}))
vi.mock('axios', () => ({ default: { get: vi.fn(), put: vi.fn() } }))
vi.mock('@/stores/depot', () => ({ usedepotStore: () => state.depot }))
vi.mock('@/stores/config', async () => {
  const { defineStore } = await import('pinia')
  const { ref } = await import('vue')
  return { useConfigStore: defineStore('depotTestConfig', () => ({ theme: ref('light') })) }
})
vi.mock('naive-ui', () => ({
  useMessage: () => ({ info: vi.fn(), success: vi.fn(), warning: vi.fn(), error: vi.fn() })
}))
vi.mock('@/theme/mower', () => ({ mowerDarkCssVariables: {}, mowerLightCssVariables: {} }))
vi.mock('echarts/core', () => ({ use: vi.fn() }))
vi.mock('echarts/renderers', () => ({ CanvasRenderer: {} }))
vi.mock('echarts/charts', () => ({ LineChart: {} }))
vi.mock('echarts/components', () => ({
  GridComponent: {},
  TooltipComponent: {},
  DataZoomComponent: {},
  MarkLineComponent: {}
}))
vi.mock('vue-echarts', async () => {
  const { h } = await import('vue')
  return {
    default: {
      props: ['option', 'autoresize'],
      setup: (props) => () => h('chart', { option: props.option })
    },
    THEME_KEY: Symbol('chart-theme')
  }
})
vi.mock('@/components/HelpText.vue', () => ({ default: () => null }))
vi.mock('@/components/DepotBaselinePicker.vue', async () => {
  const { h } = await import('vue')
  return {
    default: {
      props: ['modelValue', 'history', 'disabled'],
      setup:
        (props, { emit }) =>
        () =>
          h('baseline-picker', {
            modelValue: props.modelValue,
            disabled: props.disabled,
            onChange: (value) => emit('update:modelValue', value)
          })
    }
  }
})

const { descriptor } = parse(readFileSync(new URL('./depot.vue', import.meta.url), 'utf8'))
const { bindings } = compileScript(descriptor, { id: 'depot-preferences-test' })
Depot.render = new Function(
  'Vue',
  compile(descriptor.template.content, {
    mode: 'function',
    prefixIdentifiers: true,
    bindingMetadata: bindings
  }).code
)(Vue)

function element(type, text = '') {
  return markRaw({
    type,
    text,
    props: {},
    children: [],
    parent: null,
    offsetHeight: 0,
    style: { setProperty() {} },
    getBoundingClientRect: () => ({ height: 0 }),
    querySelector: () => null
  })
}

const renderer = createRenderer({
  createElement: element,
  createText: (text) => element('text', text),
  createComment: (text) => element('comment', text),
  setText: (node, text) => (node.text = text),
  setElementText(node, text) {
    node.text = text
    node.children = []
  },
  patchProp: (node, key, _previous, value) => (node.props[key] = value),
  parentNode: (node) => node.parent,
  nextSibling: (node) => node.parent?.children[node.parent.children.indexOf(node) + 1],
  insert(node, parent, anchor = null) {
    if (node.parent) node.parent.children.splice(node.parent.children.indexOf(node), 1)
    node.parent = parent
    parent.children.splice(
      anchor ? parent.children.indexOf(anchor) : parent.children.length,
      0,
      node
    )
  },
  remove(node) {
    node.parent?.children.splice(node.parent.children.indexOf(node), 1)
    node.parent = null
  },
  setScopeId() {}
})

const descendants = (node) => [node, ...node.children.flatMap(descendants)]
const content = (node) => node.text + node.children.map(content).join('')
const wrapper = (tag) => ({
  setup:
    (_props, { attrs, slots }) =>
    () =>
      h(tag, attrs, [slots.default?.(), slots.trigger?.(), slots.action?.()])
})
const clone = (value) => JSON.parse(JSON.stringify(value))
let app
let root
let storage
let saved

async function settle() {
  for (let count = 0; count < 10; count++) await nextTick()
}

function mount() {
  root = element('root')
  app = renderer.createApp(Depot)
  for (const name of ['card', 'icon', 'tag', 'tooltip', 'dropdown', 'alert', 'empty', 'space']) {
    app.component(`n-${name}`, wrapper(name))
  }
  app.component('n-button', wrapper('button'))
  for (const name of ['radio-group', 'radio-button', 'select', 'checkbox', 'input']) {
    app.component(`n-${name}`, wrapper(name))
  }
  app.component('n-drawer', {
    props: ['show'],
    setup:
      (props, { slots }) =>
      () =>
        props.show ? h('drawer', slots.default?.()) : null
  })
  app.component('n-drawer-content', wrapper('drawer-content'))
  app.mount(root)
  return useDepotPreferencesStore()
}

function node(type, predicate = () => true) {
  return descendants(root).find((item) => item.type === type && predicate(item))
}

beforeEach(() => {
  setActivePinia(createPinia())
  storage = { getItem: vi.fn(), setItem: vi.fn(), removeItem: vi.fn() }
  vi.stubGlobal('localStorage', storage)
  saved = {
    favorites: ['龙门币'],
    view: { ...DEFAULT_VIEW_PREFS, sortMode: 'name' },
    baseline: { ...DEFAULT_BASELINE_CONFIG, preset: '7d' }
  }
  axios.get.mockImplementation(async () => ({ data: { depot: clone(saved) } }))
  axios.put.mockImplementation(async (_url, payload) => {
    saved = { ...saved, ...clone(payload.depot) }
    return { data: { depot: clone(saved) } }
  })
  state.depot = reactive({
    report: {
      depot: [
        {
          'A 常用资源': {
            龙门币: { number: 200, sort: 1 },
            合成玉: { number: 600, sort: 2 }
          }
        },
        '',
        '200'
      ]
    },
    loading: false,
    reportLoaded: true,
    reportError: '',
    historyError: '',
    history: [
      { at: 100, items: { 龙门币: 100, 合成玉: 600 }, complete: true },
      { at: 200, items: { 龙门币: 200, 合成玉: 600 }, complete: true }
    ],
    loadReport: vi.fn(async () => {})
  })
})

afterEach(() => {
  app?.unmount()
  app = null
  vi.unstubAllGlobals()
  vi.resetAllMocks()
})

it('leaves wheel scrolling on the depot page to the browser', async () => {
  mount()
  await settle()

  const page = node('div', (item) => item.props.class === 'depot-page')
  expect(page?.props).toHaveProperty('data-native-wheel', '')
})

describe('depot page preference persistence', () => {
  it.each([
    [
      [null],
      [
        ['A', 12],
        ['B', 4],
        ['C', 12]
      ]
    ],
    [[['C', 25]], [['C', 24]]],
    [[], []]
  ])('首次打开仓库时按已知分类和有限的卡片数占位', async (groups, expected) => {
    storage.getItem.mockImplementation((key) =>
      key === 'mower_skeleton_shape:depot'
        ? JSON.stringify({ groups, currencies: ['龙门币', '旧物资名'], exp: 'false' })
        : null
    )
    state.depot.reportLoaded = false
    state.depot.report = null
    mount()
    await settle()
    const page = app._instance.setupState
    expect(page.skeletonGroups.map(({ key, count }) => [key, count])).toEqual(expected)
    expect(page.skeletonShape.currencies).toEqual(['龙门币'])
    expect(content(root)).not.toContain('旧物资名')
    expect(page.depotSkeleton).toBe(true)
  })

  it('loads saved instance preferences on mount and displays them in the actual page controls', async () => {
    const preferences = mount()
    await settle()
    expect(preferences.loaded).toBe(true)
    expect(axios.get).toHaveBeenCalledWith(expect.stringMatching(/\/gui\/depot$/), {
      timeout: 5000
    })
    expect(node('select').props.value).toBe('name')
    expect(node('baseline-picker').props.modelValue.preset).toBe('7d')
    const star = node('button', (item) => item.props.class?.includes('card-star-btn starred'))
    expect(star.props['data-tip']).toBe('取消关注')
    expect(storage.getItem).not.toHaveBeenCalled()
    expect(axios.put).not.toHaveBeenCalled()
  })

  it('keeps preference controls disabled after a read failure until the page retry succeeds', async () => {
    axios.get.mockRejectedValueOnce(new Error('offline'))
    const preferences = mount()
    await settle()
    expect(node('radio-group', (item) => item.props.name === 'stockFilter').props.disabled).toBe(
      true
    )
    expect(node('select').props.disabled).toBe(true)
    expect(node('baseline-picker').props.disabled).toBe(true)
    expect(content(root)).toContain('仓库偏好读取失败')
    node('button', (item) => content(item).trim() === '重试').props.onClick()
    await settle()
    expect(preferences.loaded).toBe(true)
    expect(node('select').props.disabled).toBe(false)
    expect(node('baseline-picker').props.disabled).toBe(false)
    expect(axios.put).not.toHaveBeenCalled()
  })

  it('persists favorites, filters and baseline edits from page events without browser writes', async () => {
    const preferences = mount()
    await settle()
    node('button', (item) => item.props.class?.includes('card-star-btn starred')).props.onClick({
      stopPropagation() {}
    })
    await settle()
    expect(saved.favorites).toEqual([])
    node('radio-group', (item) => item.props.name === 'stockFilter').props['onUpdate:value'](
      'owned'
    )
    await settle()
    expect(saved.view.stockFilter).toBe('owned')
    expect(saved.view.sortMode).toBe('name')
    node('baseline-picker').props.onChange({ ...DEFAULT_BASELINE_CONFIG, preset: '30d' })
    await settle()
    expect(saved.baseline.preset).toBe('30d')
    expect(preferences.baseline.preset).toBe('30d')
    expect(axios.put.mock.calls.map((call) => Object.keys(call[1].depot))).toEqual([
      ['favorites'],
      ['view'],
      ['baseline']
    ])
    expect(storage.setItem).not.toHaveBeenCalled()
    expect(storage.removeItem).not.toHaveBeenCalled()
  })
})

describe('depot card sparklines', () => {
  function points(name) {
    const card = node('article', (item) =>
      descendants(item).some((child) => child.props['data-tip'] === name)
    )
    return descendants(card).find((item) => item.type === 'polyline')?.props.points
  }

  it('reuses visible item histories across sorting, filtering and preference acknowledgements', async () => {
    saved.baseline = { ...DEFAULT_BASELINE_CONFIG }
    const read = vi.fn(() => 50)
    state.depot.history.unshift({
      at: 50,
      items: {
        get 龙门币() {
          return read()
        },
        合成玉: 100
      }
    })
    mount()
    await settle()

    expect(points('龙门币')).toBe('2,22 44,15.3 86,2')
    expect(read).toHaveBeenCalled()
    read.mockClear()
    node('select').props['onUpdate:value']('count-asc')
    await settle()
    expect(saved.view.sortMode).toBe('count-asc')
    expect(content(node('article'))).toContain('龙门币')
    const stock = node('radio-group', (item) => item.props.name === 'stockFilter')
    stock.props['onUpdate:value']('favorite')
    await settle()
    expect(descendants(root).filter((item) => item.type === 'article')).toHaveLength(1)
    stock.props['onUpdate:value']('all')
    await settle()
    expect(points('龙门币')).toBe('2,22 44,15.3 86,2')
    expect(points('合成玉')).toBe('2,22 44,2 86,2')
    expect(read).not.toHaveBeenCalled()
  })

  it('reads a hidden item only when it becomes visible, using the latest history', async () => {
    saved.baseline = { ...DEFAULT_BASELINE_CONFIG }
    saved.view.stockFilter = 'favorite'
    mount()
    await settle()
    const read = vi.fn(() => 1200)
    state.depot.history.unshift({
      at: 50,
      items: {
        get 合成玉() {
          return read()
        }
      }
    })
    await settle()
    expect(read).not.toHaveBeenCalled()
    node('radio-group', (item) => item.props.name === 'stockFilter').props['onUpdate:value']('all')
    await settle()
    expect(points('合成玉')).toBe('2,2 44,22 86,22')
    expect(read).toHaveBeenCalled()
  })

  it('tracks replacement, missing keys and explicit nulls at unchanged timestamps', async () => {
    mount()
    await settle()
    expect(points('龙门币')).toBe('2,22 86,2')
    state.depot.history = [
      { at: 100, items: { 龙门币: 300 } },
      { at: 200, items: { 龙门币: 200 } }
    ]
    await settle()
    expect(points('龙门币')).toBe('2,2 86,22')
    const first = state.depot.history[0]
    delete first.items.龙门币
    await settle()
    expect(points('龙门币')).toBeUndefined()
    first.items.龙门币 = 200
    await settle()
    expect(points('龙门币')).toBe('2,22 86,22')
    first.items.龙门币 = null
    first.complete = true
    await settle()
    expect(points('龙门币')).toBeUndefined()
    delete first.items.龙门币
    await settle()
    expect(points('龙门币')).toBe('2,22 86,2')
  })

  it('updates a derived line when its first source appears or a saved value overrides it', async () => {
    state.depot.report.depot[0]['A 常用资源']['玉+卷'] = { number: 1, sort: 3 }
    state.depot.history[0] = { at: 100, items: {} }
    mount()
    await settle()
    expect(points('玉+卷')).toBeUndefined()
    const items = state.depot.history[0].items
    items.合成玉 = 1200
    await settle()
    expect(points('玉+卷')).toBe('2,2 86,22')
    items['玉+卷'] = 0
    await settle()
    expect(points('玉+卷')).toBe('2,22 86,2')
  })

  it('slices raw snapshots before validation and keeps the full series in the drawer', async () => {
    const [first, last] = state.depot.history
    state.depot.history = [first, ...Array.from({ length: 119 }, () => ({})), last]
    mount()
    await settle()
    expect(points('龙门币')).toBeUndefined()
    node('article', (item) => content(item).includes('龙门币')).props.onClick()
    await settle()
    expect(node('chart').props.option.series[0].data).toEqual([100, 200])
  })
})

describe('depot derived item trends', () => {
  const expectedSeries = {
    '玉+卷': [0.1, 1.1],
    '玉+卷+石': [0.2, 2.2],
    '额外+碎片': [0.3, 3.3],
    '额外+碎片+土': [0.4, 4.4],
    '全部经验（计算）': [15600, 3200]
  }

  function prepareDerivedItems() {
    const categories = state.depot.report.depot[0]
    for (const [name, values] of Object.entries(expectedSeries)) {
      const category = name === '全部经验（计算）' ? 'B 作战记录' : 'A 常用资源'
      categories[category] ||= {}
      categories[category][name] = { number: values[1], sort: 100 }
    }
    state.depot.history = [
      {
        at: 100,
        items: {
          合成玉: 600,
          '玉+卷': 0.1,
          '玉+卷+石': 0.2,
          '额外+碎片': 0.3,
          '额外+碎片+土': 0.4,
          基础作战记录: 2,
          初级作战记录: 3,
          中级作战记录: 4,
          高级作战记录: 5
        },
        complete: true
      },
      {
        at: 200,
        items: {
          合成玉: 600,
          '玉+卷': 1.1,
          '玉+卷+石': 2.2,
          '额外+碎片': 3.3,
          '额外+碎片+土': 4.4,
          基础作战记录: 1,
          中级作战记录: 1,
          高级作战记录: 1
        },
        complete: true
      }
    ]
  }

  function derivedCard(name) {
    return node(
      'article',
      (item) =>
        item.props.class?.includes('is-derived') &&
        descendants(item).some((child) => child.props['data-tip'] === name)
    )
  }

  it('renders sparklines and opens the recorded series from all five derived item cards', async () => {
    prepareDerivedItems()
    mount()
    await settle()

    for (const [name, values] of Object.entries(expectedSeries)) {
      const card = derivedCard(name)
      expect(descendants(card).some((item) => item.type === 'polyline')).toBe(true)
      card.props.onClick()
      await settle()
      expect(node('drawer-content').props.title).toBe(name)
      expect(node('chart').props.option.series[0]).toMatchObject({ name, data: values })
    }
  })

  it('settles experience and lmd in the page overview and shows the exp cost in the detail', async () => {
    prepareDerivedItems()
    state.depot.report.depot[0]['B 作战记录']['全部经验（计算）'] = { number: 2811086, sort: 100 }
    state.depot.report.depot[0]['A 常用资源']['龙门币'] = { number: 3000000, sort: 1 }
    mount()
    await settle()

    // 顶部总览：经验和龙门币共同结算（龙门币不足时取小）。
    const overview = node('div', (item) => item.props.class?.includes('hero-exp-forecast'))
    expect(overview).toBeTruthy()
    const overviewText = content(overview)
    expect(overviewText).toContain('预计可培养')
    // 右上角是这一组目标的养成消耗，不是库存总量。
    expect(overviewText).toContain('预计消耗 2,420,000经验/2,669,592龙门币')
    expect(overviewText).not.toContain('2,811,086经验')
    expect(overviewText).toContain('六星')
    expect(overviewText).toContain('精二 90')
    expect(overviewText).not.toContain('精一 55')

    node('div', (item) => item.props.class?.includes('asset-card-exp')).props.onClick()
    await settle()

    const drawer = node('drawer-content')
    expect(drawer.props.title).toBe('全部经验（计算）')
    const detailText = content(drawer)
    expect(detailText).toContain('预计可培养（仅按经验）')
    // 详情页右上角同样给预计消耗，而不是库存里的经验总量。
    expect(detailText).toContain('预计消耗 2,420,000经验')
    expect(detailText).not.toContain('2,811,086 经验')
    expect(detailText).toContain('四星')
    expect(detailText).not.toContain('预计可培养（仅按龙门币）')
    expect(detailText).toContain('统计时间跨度')
    expect(detailText.indexOf('统计时间跨度')).toBeLessThan(
      detailText.indexOf('预计可培养（仅按经验）')
    )
  })

  it('switches the overview between max and module training levels', async () => {
    prepareDerivedItems()
    state.depot.report.depot[0]['B 作战记录']['全部经验（计算）'] = { number: 2811086, sort: 100 }
    state.depot.report.depot[0]['A 常用资源']['龙门币'] = { number: 3000000, sort: 1 }
    mount()
    await settle()

    const overview = node('div', (item) => item.props.class?.includes('hero-exp-forecast'))
    const toggle = node('button', (item) => item.props.class?.includes('exp-training-toggle'))
    expect(toggle).toBeTruthy()
    expect(content(toggle)).toBe('拉满练度')
    expect(content(overview)).toContain('精二 90')
    expect(content(overview)).toContain('精二 80')
    expect(content(overview)).toContain('精二 70')

    toggle.props.onClick()
    await settle()

    expect(content(toggle)).toBe('模组练度')
    expect(content(overview)).toContain('精二 60')
    expect(content(overview)).toContain('精二 50')
    expect(content(overview)).toContain('精二 40')
    expect(content(overview)).not.toContain('精二 90')
    expect(content(overview)).toContain('预计消耗 2,672,296经验/2,909,566龙门币')

    // 详情页的预计消耗同样跟随切换后的目标。
    node('div', (item) => item.props.class?.includes('asset-card-exp')).props.onClick()
    await settle()
    expect(content(node('drawer-content'))).toContain('预计消耗 2,731,127经验')
  })

  it('shows an lmd-only capacity list in the lmd detail', async () => {
    state.depot.report.depot[0]['A 常用资源']['龙门币'] = { number: 3000000, sort: 1 }
    mount()
    await settle()

    const card = descendants(root).find(
      (item) => item.props.class?.includes('asset-card') && content(item).includes('龙门币')
    )
    expect(card).toBeTruthy()
    card.props.onClick()
    await settle()

    const drawer = node('drawer-content')
    expect(drawer.props.title).toBe('龙门币')
    const text = content(drawer)
    expect(text).toContain('预计可培养（仅按龙门币）')
    // 详情页右上角同样给预计消耗，而不是库存里的龙门币总量。
    expect(text).toContain('预计消耗 2,892,018龙门币')
    expect(text).not.toContain('3,000,000 龙门币')
    expect(text).toContain('3,000,000')
    expect(text).toContain('六星')
    expect(text).not.toContain('预计可培养（仅按经验）')
  })

  it('renders zero capacity as a dash in both the overview and the detail', async () => {
    prepareDerivedItems()
    state.depot.report.depot[0]['B 作战记录']['全部经验（计算）'] = { number: 0, sort: 100 }
    state.depot.report.depot[0]['A 常用资源']['龙门币'] = { number: 0, sort: 1 }
    mount()
    await settle()
    node('div', (item) => item.props.class?.includes('asset-card-exp')).props.onClick()
    await settle()

    const counts = descendants(root).filter((item) =>
      item.props.class?.includes('exp-training-count')
    )
    expect(counts).toHaveLength(6)
    expect(counts.every((item) => content(item) === '0')).toBe(true)
    const overviewText = content(
      node('div', (item) => item.props.class?.includes('hero-exp-forecast'))
    )
    // 数量为 0 时显示 0，消耗也随之为 0。
    expect(overviewText).toContain('预计消耗 0经验/0龙门币')
    expect(content(node('drawer-content'))).toContain('预计消耗 0经验')
  })

  it('shows exhausted experience as zero and omits an unrelated partial scan', async () => {
    prepareDerivedItems()
    state.depot.history = [
      state.depot.history[0],
      { at: 150, items: { 龙门币: 100 } },
      { at: 200, items: {}, complete: true }
    ]
    mount()
    await settle()
    node('div', (item) => item.props.class?.includes('asset-card-exp')).props.onClick()
    await settle()

    const option = node('chart').props.option
    expect(option.series[0].data).toEqual([15600, 0])
    expect(option.xAxis.data).toHaveLength(2)
  })

  it('shows an empty state when fewer than two experience observations are available', async () => {
    prepareDerivedItems()
    state.depot.history = [state.depot.history[0], { at: 200, items: { 龙门币: 100 } }]
    mount()
    await settle()

    expect(
      descendants(derivedCard('全部经验（计算）')).some((item) => item.type === 'polyline')
    ).toBe(false)
    node('div', (item) => item.props.class?.includes('asset-card-exp')).props.onClick()
    await settle()

    expect(node('chart')).toBeUndefined()
    expect(
      node('empty', (item) => item.props.class === 'detail-empty-view').props.description
    ).toBe('有效历史记录少于 2 次，暂无法生成趋势曲线')
  })
})
