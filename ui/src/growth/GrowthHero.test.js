import { describe, expect, it, vi } from 'vitest'
import { createSSRApp, effectScope } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { setup as setupCssRenderSsr } from '@css-render/vue3-ssr'
import { createMemoryHistory, createRouter } from 'vue-router'
import { taskState } from '@/configuration/taskState'
import GrowthHero from './GrowthHero.vue'

vi.mock('vue', async (original) => ({
  ...(await original()),
  useSSRContext: () => ({ modules: new Set() })
}))

describe('当前训练真实状态', () => {
  it.each([
    ['arranging', '安排中', '正在安排'],
    ['training', '训练中', '正在训练'],
    ['waiting_collect', '待收取', '本阶段训练已完成，等待收取']
  ])('%s 保留对应状态和说明', (status, label, text) => {
    const scope = effectScope()
    const component = scope.run(() =>
      GrowthHero.setup(
        {
          operators: [],
          training: {
            entry: { status },
            op: { name: '测试干员' },
            rec: { skill_name: '测试技能', current_level: 1 },
            target: 3
          }
        },
        { expose: vi.fn(), emit: vi.fn() }
      )
    )
    expect(component.trainingStatusLabel.value).toBe(label)
    expect(component.stateLine.value).toContain(text)
    if (status !== 'training') expect(component.stateLine.value).not.toContain('正在训练')
    scope.stop()
  })
})

describe('养成自动化开关', () => {
  it.each([
    [false, false, true],
    [false, true, false],
    [true, false, false],
    [true, true, false]
  ])(
    '自动合成为 %s、技能专精为 %s 时呈现相应开关状态和任务链接',
    async (autoCrafting, enabled, disabled) => {
      const app = createSSRApp(GrowthHero, {
        autoCrafting,
        masteryState: taskState(
          { enable_crafting: autoCrafting, enable_mastery: enabled },
          'training'
        ),
        maaGrowth: true
      })
      const router = createRouter({
        history: createMemoryHistory(),
        routes: [{ path: '/tasks/mastery', component: { render: () => null } }]
      })
      app.use(router)
      setupCssRenderSsr(app)
      const html = await renderToString(app)
      const switches = [...html.matchAll(/<[^>]*role="switch"[^>]*>/g)].map(([tag]) => tag)
      expect(switches).toHaveLength(3)
      expect(switches[0]).toContain('aria-label="自动合成"')
      expect(switches[0]).not.toContain('n-switch--disabled')
      expect(switches[1]).toContain('aria-label="启用技能专精"')
      expect(switches[1].includes('n-switch--disabled')).toBe(disabled)
      expect(switches[1]).toContain(`aria-checked="${enabled}"`)
      expect(switches[2]).toContain('aria-label="MAA 干员培养"')
      expect(switches[2].includes('n-switch--disabled')).toBe(!autoCrafting)
      expect(switches[2]).toContain('aria-checked="true"')
      const masteryLink = html.match(/<a [^>]*href="\/tasks\/mastery"[^>]*>.*?<\/a>/)?.[0]
      expect(masteryLink).toContain('技能专精')
    }
  )
})
