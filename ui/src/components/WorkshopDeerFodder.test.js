import { createSSRApp, h } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { expect, it, vi } from 'vitest'
import WorkshopDeerFodder from './WorkshopDeerFodder.vue'

vi.mock('naive-ui', async (importOriginal) => ({
  ...(await importOriginal()),
  NSelect: { render: () => h('select') }
}))

const { updates } = vi.hoisted(() => ({ updates: {} }))
vi.mock('./MowerInputNumber.vue', () => ({
  default: {
    props: ['inputProps'],
    emits: ['update:value'],
    setup(props, { emit }) {
      updates[props.inputProps['aria-label']] = (value) => emit('update:value', value)
      return () => h('input')
    }
  }
}))

it('保留清空前的成品上限，显式输入 0 才取消上限', async () => {
  const group = { item_names: ['碳素'], children_lower_limit: 20, self_upper_limit: 9999 }
  const app = createSSRApp(WorkshopDeerFodder, { modelValue: [group] })
  app.provide('axios', {})
  await renderToString(app)
  updates['成品库存上限'](null)
  expect(group.self_upper_limit).toBe(9999)
  updates['成品库存上限'](0)
  expect(group.self_upper_limit).toBe(0)
})
