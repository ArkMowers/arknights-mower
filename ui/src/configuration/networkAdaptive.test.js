import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createSSRApp, h, reactive, ref } from 'vue'
import { renderToString } from 'vue/server-renderer'
import RunOrderTask from './tasks/RunOrderTask.vue'
import AdvancedSection from './sections/AdvancedSection.vue'

const state = vi.hoisted(() => ({ config: null, checks: [], helps: [] }))
vi.mock('@/stores/config', () => ({ useConfigStore: () => state.config }))
vi.mock('pinia', async () => ({ storeToRefs: (await import('vue')).toRefs }))
vi.mock('@/components/HelpText.vue', async () => {
  const { h } = await import('vue')
  return {
    default: {
      setup:
        (_, { slots }) =>
        () =>
          h('aside', slots.default?.())
    }
  }
})
vi.mock('@/components/MowerInputNumber.vue', async () => {
  const { h } = await import('vue')
  return {
    default: { props: ['value'], setup: (props) => () => h('input', { value: props.value }) }
  }
})
vi.mock('naive-ui', async (original) => {
  const library = await original()
  const { h } = await import('vue')
  const wrapper = (name) => ({
    inheritAttrs: false,
    props: ['checked', 'value', 'title', 'label'],
    setup(props, { attrs, slots }) {
      // 跑单使用复选框，设置中的开关使用 n-switch；两者都按无障碍名称登记。
      if (name === 'NCheckbox' || name === 'NSwitch')
        state.checks.push({
          label: attrs['aria-label'],
          checked: name === 'NSwitch' ? props.value : props.checked,
          update: attrs['onUpdate:checked'] ?? attrs['onUpdate:value']
        })
      return () => h('div', { 'data-control': name }, [props.title, props.label, slots.default?.()])
    }
  })
  return {
    ...library,
    ...Object.fromEntries(
      Object.keys(library)
        .filter((name) => /^N[A-Z]/.test(name))
        .map((name) => [name, wrapper(name)])
    )
  }
})

beforeEach(() => {
  state.config = reactive({
    runtime_platform: 'windows',
    manager_owned_device: false,
    maa_path: 'D:/MAA',
    run_order_delay: 3.75,
    run_order_grandet_mode: { enable: true, buffer_time: 22, back_to_index: false },
    run_order_network_adaptive: false,
    waiting_scene_network_adaptive: false,
    waiting_scene: { CONNECTING: [3, 10] },
    screenshot_interval: 200,
    selection_poll_interval: 0.5,
    selection_transition_timeout: 5
  })
})

async function render(component) {
  state.checks = []
  const app = createSSRApp({ render: () => h(component) })
  app.provide('mobile', ref(false))
  return renderToString(app)
}

const check = (label) => state.checks.find((item) => item.label === label)

describe('network adaptive switches', () => {
  it('bind independently in run orders and advanced parameters without changing base timing', async () => {
    const orderHtml = await render(RunOrderTask)
    expect(check('跑单网络自适应').checked).toBe(false)
    expect(orderHtml.match(/最多补偿\s*(\d+)\s*秒/)[1]).toBe('90')
    check('跑单网络自适应').update(true)
    expect(state.config.run_order_network_adaptive).toBe(true)
    expect(state.config.waiting_scene_network_adaptive).toBe(false)

    const advancedHtml = await render(AdvancedSection)
    expect(advancedHtml).toContain('截图最短间隔')
    expect(advancedHtml).toContain(
      '关闭此项不影响跑单已有的补偿。两种补偿同时生效时取较大值，不叠加。'
    )
    expect(advancedHtml).toContain('只有超过上限一半的时长才参与计算')
    expect(advancedHtml).toContain('最多延长 90 秒')
    check('等待场景网络自适应').update(true)
    await render(RunOrderTask)
    check('跑单网络自适应').update(false)

    expect(state.config.run_order_network_adaptive).toBe(false)
    expect(state.config.waiting_scene_network_adaptive).toBe(true)
    expect(state.config.run_order_delay).toBe(3.75)
    expect(state.config.run_order_grandet_mode).toEqual({
      enable: true,
      buffer_time: 22,
      back_to_index: false
    })
    expect(state.config.waiting_scene).toEqual({ CONNECTING: [3, 10] })
  })

  it('keeps the per-instance waiting switch for managed instances while the manager owns timing', async () => {
    state.config.manager_owned_device = true
    const html = await render(AdvancedSection)
    expect(html).not.toContain('截图最短间隔')
    expect(html).not.toContain('场景等待参数')
    expect(check('等待场景网络自适应').checked).toBe(false)
    check('等待场景网络自适应').update(true)
    expect(state.config.waiting_scene_network_adaptive).toBe(true)
    expect(state.config.run_order_network_adaptive).toBe(false)
    // 跑单设置不再重复放置等待开关。
    await render(RunOrderTask)
    expect(check('等待场景网络自适应')).toBeUndefined()
  })
})
