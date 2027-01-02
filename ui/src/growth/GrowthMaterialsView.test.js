import { describe, expect, it, vi } from 'vitest'
import { createSSRApp, effectScope, reactive } from 'vue'
import { renderToString } from 'vue/server-renderer'
import GrowthMaterialsView from './GrowthMaterialsView.vue'

vi.mock('vue', async (original) => ({
  ...(await original()),
  useSSRContext: () => ({ modules: new Set() })
}))

function setup(summary) {
  const scope = effectScope()
  const component = scope.run(() =>
    GrowthMaterialsView.setup(reactive({ summary }), { expose: vi.fn(), emit: vi.fn() })
  )
  return { component, stop: () => scope.stop() }
}

describe('材料页成品与合成状态', () => {
  it('按万显示时悬停提示和读屏说明保留精确数量', async () => {
    const material = { id: '4001', name: '龙门币', owned: 12345, required: 10000 }
    const html = await renderToString(
      createSSRApp(GrowthMaterialsView, {
        totalGoals: 1,
        summary: { materials: [material], missing: [], crafting: [] }
      })
    )
    expect(html).toContain('1.2万')
    const exact = '龙门币：库存 12,345 / 需要 10,000'
    expect(html).toContain(`data-tip="${exact}"`)
    expect(html).toContain(`aria-description="${exact}"`)
  })

  it('在重点资源和材料明细中显示未知库存并保留实测零值', async () => {
    const materials = [
      { id: '32001', name: '芯片助剂', owned: 0, required: 3 },
      { id: '4006', name: '采购凭证', owned: null, required: 270 }
    ]
    const html = await renderToString(
      createSSRApp(GrowthMaterialsView, {
        totalGoals: 1,
        summary: { materials, missing: [{ ...materials[1], count: 270 }], crafting: [] }
      })
    )
    expect(html.match(/data-tip="采购凭证：库存 —/g)).toHaveLength(2)
    expect(html.match(/aria-description="采购凭证：库存 —/g)).toHaveLength(2)
    expect(html.match(/data-tip="芯片助剂：库存 0/g)).toHaveLength(2)
    expect(html.match(/aria-description="芯片助剂：库存 0/g)).toHaveLength(2)
    expect(html).toContain('采购凭证 —')
  })

  it('显示上次持有量时仍按可用库存判断备料', async () => {
    const material = { id: '32001', name: '芯片助剂', owned: null, display_owned: 3, required: 1 }
    const html = await renderToString(
      createSSRApp(GrowthMaterialsView, {
        totalGoals: 1,
        summary: {
          available: false,
          craftable: false,
          materials: [material],
          missing: [{ ...material, count: 1 }],
          crafting: []
        }
      })
    )
    expect(html.match(/data-tip="芯片助剂：库存 3/g)).toHaveLength(2)
    expect(html.match(/aria-description="芯片助剂：库存 3/g)).toHaveLength(2)
    expect(html).toContain('资源待备')
    expect(html).not.toContain('库存可以覆盖当前计划')
  })

  it('底料足够但成品未备齐时显示可合成，不能从空原料缺口推断现货充足', () => {
    const { component, stop } = setup({
      available: false,
      craftable: true,
      materials: [{ id: '30013', owned: 0, required: 2 }],
      missing: []
    })
    expect(component.status.value).toBe('可合成')
    expect(component.statusType.value).toBe('warning')
    expect(component.readableLine.value).toContain('成品尚未备齐')
    stop()
  })

  it('仅缺龙门币时保留资源待备提示', () => {
    const { component, stop } = setup({
      available: false,
      craftable: false,
      materials: [
        { id: '30013', owned: 2, required: 2 },
        { id: '4001', owned: 0, required: 10000 }
      ],
      missing: [{ id: '4001', count: 10000 }]
    })
    expect(component.status.value).toBe('资源待备')
    expect(component.statusType.value).toBe('warning')
    expect(component.readableLine.value).toContain('资源缺口 1 项')
    expect(component.readyCount.value).toBe(1)
    expect(component.materialRows.value).toHaveLength(1)
    expect(component.directRows.value).toHaveLength(2)
    stop()
  })

  it('成品库存覆盖需求时显示材料充足', () => {
    const { component, stop } = setup({
      available: true,
      craftable: true,
      materials: [{ id: '30013', owned: 2, required: 2 }],
      missing: []
    })
    expect(component.status.value).toBe('材料充足')
    expect(component.statusType.value).toBe('success')
    expect(component.readableLine.value).toBe('库存可以覆盖当前计划')
    stop()
  })
})
