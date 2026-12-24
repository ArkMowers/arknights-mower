import { createSSRApp, reactive } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { describe, expect, it, vi } from 'vitest'
import SettingsPreviewChoice from './SettingsPreviewChoice.vue'

const options = [
  { label: '亮色', value: 'light' },
  { label: '暗色', value: 'dark', disabled: true },
  { label: '跟随系统', value: 'system' }
]

describe('外观预览单选', () => {
  it('整组只有一个 Tab 停靠点，选项不可用时从第一个可用项进入', async () => {
    for (const value of ['system', 'dark', '']) {
      const app = createSSRApp(SettingsPreviewChoice, {
        value,
        options,
        label: '显示主题',
        descriptionId: 'theme-description'
      })
      app.component('NIcon', { render: () => null })
      const html = await renderToString(app)
      expect(html).toContain('aria-describedby="theme-description"')
      const buttons = html.match(/<button[^>]*>/g)
      expect(buttons.filter((button) => button.includes('tabindex="0"'))).toEqual([
        buttons[value === 'system' ? 2 : 0]
      ])
      expect(buttons[1]).toContain('disabled')
      expect(buttons[2]).toContain(`aria-checked="${value === 'system'}"`)
    }
  })

  it('只传保存状态时也禁用整组预览，保留上次确认的选项', async () => {
    const app = createSSRApp(SettingsPreviewChoice, {
      value: 'system',
      options,
      busy: true,
      label: '任务列表显示'
    })
    app.component('NIcon', { render: () => null })
    const html = await renderToString(app)
    expect(html).toContain('aria-disabled="true"')
    const buttons = html.match(/<button[^>]*>/g)
    expect(buttons.every((button) => button.includes(' disabled'))).toBe(true)
    expect(buttons[2]).toContain('aria-checked="true"')
  })

  it('用方向键循环切换，跳过禁用项并通过按钮提交，组合键交还浏览器', async () => {
    const props = reactive({ options, value: 'light', disabled: false })
    let component
    const app = createSSRApp(
      {
        ...SettingsPreviewChoice,
        setup(_, context) {
          component = SettingsPreviewChoice.setup(props, context)
          return component
        }
      },
      props
    )
    app.component('NIcon', { render: () => null })
    await renderToString(app)
    const children = options.map(() => ({ focus: vi.fn(), click: vi.fn() }))
    const event = { currentTarget: { parentElement: { children } }, preventDefault: vi.fn() }
    const press = (key, from, extra) =>
      component.move({ ...event, key, ...extra }, props.options[from])
    press('ArrowRight', 0)
    press('ArrowDown', 2)
    press('ArrowLeft', 0)
    press('Home', 2)
    press('End', 0)
    press('Tab', 0)
    press('ArrowLeft', 0, { altKey: true })
    props.busy = true
    press('ArrowUp', 0)
    props.busy = false
    props.disabled = true
    press('ArrowUp', 0)
    expect(event.preventDefault).toHaveBeenCalledTimes(5)
    for (const action of ['focus', 'click']) {
      expect(children.map((button) => button[action].mock.calls.length)).toEqual([2, 0, 3])
    }
  })
})
