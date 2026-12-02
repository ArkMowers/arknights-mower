import { renderToString } from '@vue/server-renderer'
import { createSSRApp } from 'vue'
import { createPinia } from 'pinia'
import { describe, expect, it, vi } from 'vitest'
import axios from 'axios'
import { useGuiStore } from '@/stores/gui'
import NavigationOrderDialog from './NavigationOrderDialog.vue'

vi.mock('axios', () => ({
  default: {
    get: vi.fn(async () => ({ data: { software_version_display: 'version' } })),
    put: vi.fn(async (_url, data) => ({ data }))
  }
}))
// 拖动列表和弹窗在服务端渲染时只需要画出内容。
vi.mock('vuedraggable', async () => {
  const { defineComponent, h } = await import('vue')
  return {
    default: defineComponent({
      props: ['modelValue'],
      setup:
        (props, { slots }) =>
        () =>
          h(
            'div',
            props.modelValue.map((element) => slots.item({ element }))
          )
    })
  }
})
vi.mock('naive-ui', async () => {
  const { defineComponent, h } = await import('vue')
  const plain = (tag) =>
    defineComponent({
      setup:
        (_, { slots }) =>
        () =>
          h(tag, slots.default?.())
    })
  return {
    NModal: defineComponent({
      props: ['show', 'title'],
      setup:
        (props, { slots }) =>
        () =>
          props.show ? h('section', [props.title, slots.default?.(), slots.footer?.()]) : null
    }),
    NButton: plain('button'),
    NIcon: plain('i')
  }
})

const groups = [
  {
    id: 'periodic',
    title: '定期任务',
    items: [
      { id: 'recruit', title: '公开招募' },
      { id: 'stage-plan', title: '刷理智' }
    ]
  },
  { id: 'base', title: '基建运转', items: [{ id: 'runorder', title: '跑单' }] }
]
const defaultGroups = [groups[1], { ...groups[0], items: [groups[0].items[1], groups[0].items[0]] }]

function mount() {
  let bindings
  const pinia = createPinia()
  const component = {
    ...NavigationOrderDialog,
    setup(props, context) {
      bindings = NavigationOrderDialog.setup(props, context)
      return bindings
    }
  }
  const app = createSSRApp(component, {
    show: true,
    title: '调整任务顺序',
    parts: [{ kind: 'tasks', label: '任务', groups, defaultGroups }]
  })
  app.use(pinia)
  return { app, pinia, bindings: () => bindings }
}

describe('调整右侧导航顺序的窗口', () => {
  it('按当前顺序列出分组和分组内的条目', async () => {
    const { app } = mount()
    const html = await renderToString(app)
    const order = [...html.matchAll(/data-order-(group|item)="([^"]+)"/g)].map((match) => match[2])
    expect(order).toEqual(['periodic', 'recruit', 'stage-plan', 'base', 'runorder'])
    expect(html).toContain('调整任务顺序')
    expect(html).toContain('恢复默认')
    expect(html).toContain('保存')
  })

  it('恢复默认后保存，写入默认顺序并关闭窗口', async () => {
    const { app, pinia, bindings } = mount()
    await renderToString(app)
    const gui = useGuiStore(pinia)
    await gui.load()
    const { restoreDefault, save } = bindings()
    restoreDefault()
    await save()
    expect(axios.put).toHaveBeenLastCalledWith(
      expect.any(String),
      {
        task_navigation_order: {
          groups: ['base', 'periodic'],
          entries: ['runorder', 'stage-plan', 'recruit']
        }
      },
      expect.any(Object)
    )
    expect(gui.taskNavigationOrder.groups).toEqual(['base', 'periodic'])
  })
})
