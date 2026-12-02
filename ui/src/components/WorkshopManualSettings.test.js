import { renderToString } from '@vue/server-renderer'
import { createSSRApp } from 'vue'
import { describe, expect, it, vi } from 'vitest'
import WorkshopManualSettings from './WorkshopManualSettings.vue'

// Naive UI 的弹出层在服务端渲染时需要 document；列表只需要组件里的内容。
vi.mock('naive-ui', async () => {
  const { defineComponent, h } = await import('vue')
  const stub = (draw) =>
    defineComponent({ inheritAttrs: false, setup: (_, { slots, attrs }) => draw(slots, attrs) })
  const plain = (tag) =>
    stub((slots, attrs) => () => h(tag, { 'aria-label': attrs['aria-label'] }, slots.default?.()))
  const trigger = stub((slots) => () => slots.trigger?.())
  return {
    NAvatar: plain('span'),
    NButton: plain('button'),
    NIcon: plain('i'),
    NPopconfirm: trigger,
    NSwitch: plain('span'),
    NModal: stub(() => () => null),
    NSelect: plain('div'),
    NDynamicInput: plain('div'),
    NTag: plain('span'),
    NTooltip: trigger,
    NPopover: trigger
  }
})

// /item?kind=workshop-materials 的选项：产物（item）、原料与数量、龙门币和产出数量。
const recipe = (value, costs, extra = {}) => ({
  value,
  label: value,
  rarity: null,
  item: value,
  costs,
  gold: 0,
  count: 1,
  ...extra
})
const itemList = [
  recipe('碳素', { 碳: 3 }),
  recipe('碳素组', { 碳素: 3 }),
  recipe('家具零件_碳素组', { 碳素组: 1 }, { item: '家具零件', gold: 200, count: 12 }),
  recipe('聚合剂', { 提纯源岩: 1, 异铁块: 1, 酮阵列: 1 }, { rarity: 5, gold: 400 })
]

function render(itemNames, materialRarities = [], selfUpperLimit = 20) {
  return renderToString(
    createSSRApp(WorkshopManualSettings, {
      modelValue: [
        {
          operator: '九色鹿',
          enabled: true,
          items: [
            {
              item_names: itemNames,
              material_rarities: materialRarities,
              self_upper_limit: selfUpperLimit,
              children_lower_limit: 10
            }
          ]
        }
      ],
      item_list: itemList,
      operators: []
    })
  )
}

// 每组配方是否两种一行。
const pairedLists = (html) =>
  [...html.matchAll(/<ul class="([^"]*)"/g)]
    .map(([, names]) => names.split(/\s+/))
    .filter((names) => names.includes('workshop-recipes'))
    .map((names) => names.includes('workshop-recipes--pairs'))
const recipeRows = (html) => html.match(/<li class="workshop-recipe"[^>]*>[\s\S]*?<\/li>/g) ?? []
const text = (markup) =>
  markup
    .replace(/<[^>]+>/g, ' ')
    .replace(/\s+/g, ' ')
    .trim()
const icon = (name) => `/depot/${encodeURIComponent(name)}.webp`

describe('加工配置列表中的配方', () => {
  it('一种材料一行，先写产物，再写原料和数量', async () => {
    const rows = recipeRows(await render(['碳素', '碳素组']))
    expect(rows.map(text)).toEqual(['碳素 ，原料： 碳 ×3', '碳素组 ，原料： 碳素 ×3'])
    expect(rows[0].indexOf(icon('碳素'))).toBeLessThan(rows[0].indexOf(icon('碳')))
  })

  it('家具零件的配方显示家具零件的图标、产出数量和原料', async () => {
    const [row] = recipeRows(await render(['家具零件_碳素组']))
    expect(text(row)).toBe('家具零件 ×12 ，原料： 碳素组 ×1')
    expect(row).toContain(icon('家具零件'))
    expect(row).not.toContain(icon('家具零件_碳素组'))
  })

  it('都只有一种原料时可以两种一行，有多种原料的配方一种一行', async () => {
    expect(pairedLists(await render(['碳素', '碳素组', '家具零件_碳素组']))).toEqual([true])
    expect(pairedLists(await render(['碳素', '聚合剂']))).toEqual([false])
  })

  it('材料档位排在配方表上方，叠放这一档材料的图标，组下写出库存限制', async () => {
    const html = await render(['碳素'], [5])
    expect(recipeRows(html).map(text)).toEqual(['碳素 ，原料： 碳 ×3'])
    const tier = html.match(/<button[^>]*class="workshop-tier"[\s\S]*?<\/button>/)[0]
    expect(tier).toContain('aria-label="T5 材料：聚合剂，共 1 种"')
    expect(tier).toContain(icon('聚合剂'))
    expect(html.indexOf('workshop-tier')).toBeLessThan(html.indexOf('workshop-recipes'))
    expect(text(html)).toContain('成品上限 20 · 子材料下限 10')
  })

  it('成品库存上限为零时显示为无上限', async () => {
    expect(text(await render(['碳素'], [], 0))).toContain('成品无上限 · 子材料下限 10')
  })

  it('头像、干员名称和操作排在一行，材料写在下面', async () => {
    const html = await render(['碳素'])
    const head = html.match(
      /<div class="workshop-entry-head"[\s\S]*?<ul class="workshop-entry-items"/
    )[0]
    expect(head).toContain('九色鹿')
    expect(head).toContain('aria-label="编辑九色鹿配置"')
    expect(head).toContain('aria-label="删除九色鹿配置"')
    expect(head).not.toContain('workshop-recipe')
  })
})
