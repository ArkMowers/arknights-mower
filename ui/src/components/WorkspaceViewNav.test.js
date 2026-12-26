import { describe, expect, it, vi } from 'vitest'
import { createSSRApp } from 'vue'
import { renderToString } from 'vue/server-renderer'
import WorkspaceViewNav from './WorkspaceViewNav.vue'

vi.mock('vue', async (original) => ({
  ...(await original()),
  useSSRContext: () => ({ modules: new Set() })
}))

const props = {
  label: '视图',
  modelValue: 'tasks',
  panelId: 'work',
  views: [
    { key: 'overview', label: '总览' },
    { key: 'tasks', label: '任务' },
    { key: 'history', label: '历史' }
  ]
}

describe('工作区视图导航', () => {
  it('选中项是唯一的 Tab 停靠点，并标识关联内容', async () => {
    const html = await renderToString(createSSRApp(WorkspaceViewNav, props))
    const tabs = html.match(/<button[^>]+>/g)
    expect(tabs).toHaveLength(3)
    expect(tabs.filter((tag) => tag.includes('tabindex="0"'))).toEqual([tabs[1]])
    expect(tabs[1]).toContain('id="work-tab-tasks"')
    expect(tabs[1]).toContain('aria-selected="true"')
    expect(tabs[1]).toContain('aria-controls="work"')
  })

  it('保存的视图已移除时仍能用 Tab 进入首项，不替用户选中视图', async () => {
    const html = await renderToString(
      createSSRApp(WorkspaceViewNav, { ...props, modelValue: 'removed' })
    )
    const tabs = html.match(/<button[^>]+>/g)
    expect(tabs.filter((tag) => tag.includes('tabindex="0"'))).toEqual([tabs[0]])
    expect(tabs.every((tag) => tag.includes('aria-selected="false"'))).toBe(true)
  })

  it.each([
    ['ArrowLeft', 0, 2],
    ['ArrowRight', 2, 0],
    ['Home', 1, 0],
    ['End', 0, 2],
    ['Tab', 1, null],
    ['ArrowLeft', 1, null, true]
  ])('%s 从第 %i 项移动焦点并切换视图，保留浏览器快捷键', (key, start, target, altKey) => {
    const emit = vi.fn()
    const preventDefault = vi.fn()
    const children = props.views.map(() => ({ focus: vi.fn() }))
    const nav = WorkspaceViewNav.setup(props, { emit, expose: vi.fn() })
    nav.move({ key, altKey, preventDefault, currentTarget: { parentElement: { children } } }, start)
    if (target == null) {
      expect(preventDefault).not.toHaveBeenCalled()
      expect(emit).not.toHaveBeenCalled()
      return
    }
    expect(preventDefault).toHaveBeenCalledOnce()
    expect(children[target].focus).toHaveBeenCalledOnce()
    expect(emit).toHaveBeenCalledExactlyOnceWith('update:modelValue', props.views[target].key)
  })
})
