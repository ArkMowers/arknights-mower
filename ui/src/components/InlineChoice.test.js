import { createSSRApp, reactive } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { describe, expect, it, vi } from 'vitest'
import InlineChoice from './InlineChoice.vue'
import SettingsChoice from './SettingsChoice.vue'

const options = [
  { value: 'idle', label: '不做处理' },
  { value: 'home', label: '返回首页' },
  { value: 'close', label: '关闭模拟器', disabled: true }
]

describe('行内单选', () => {
  it('控件带有可读名称，保存和禁用状态属于实际获得焦点的元素', async () => {
    const app = createSSRApp(InlineChoice, {
      label: '任务结束后',
      descriptionId: 'idle-effect',
      value: 'idle',
      options,
      busy: true,
      disabled: true
    })
    const html = await renderToString(app)
    expect(html).toContain('aria-label="任务结束后，正在保存"')
    expect(html).toMatch(/<select[^>]*aria-describedby="idle-effect"/)
    expect(html).toMatch(/<select[^>]*aria-label="任务结束后"[^>]*aria-busy="true"[^>]*disabled/)
    expect(html).toMatch(/<option[^>]*value="close"[^>]*disabled[^>]*>关闭模拟器/)
  })

  it.each([undefined, '', '  '])(
    '没有控件名称时保存状态独立可读，省略空标签 (%s)',
    async (label) => {
      const app = createSSRApp(SettingsChoice, {
        label,
        value: 'idle',
        options,
        busy: true,
        disabled: true
      })
      const html = await renderToString(app)
      expect(html).toMatch(/<span[^>]*aria-label="正在保存"/)
      expect(html).not.toMatch(/<select[^>]*aria-label=/)
    }
  )

  it('分类名留在分组上，选中的条目只在所属组出现一次', async () => {
    const app = createSSRApp(InlineChoice, {
      label: '选择设置分类',
      value: 'home',
      options: [
        { label: '运行', children: options },
        { label: '界面', children: [{ value: 'light', label: '浅色' }] }
      ]
    })
    const html = await renderToString(app)
    expect(html).toMatch(/<optgroup[^>]*label="运行"[^>]*>.*返回首页.*<\/optgroup>/)
    expect(html).toMatch(/<optgroup[^>]*label="界面"[^>]*>.*浅色.*<\/optgroup>/)
    expect(html.match(/<option[^>]*value="home"/g)).toHaveLength(1)
  })

  it('把选择交给保存方，等待确认时保留原值，忽略重复值和不可用值', async () => {
    let state
    const changed = vi.fn()
    const props = reactive({ value: 'idle', options, disabled: false })
    const app = createSSRApp(
      {
        ...InlineChoice,
        setup(_, ctx) {
          state = InlineChoice.setup(props, ctx)
          return state
        }
      },
      { label: '任务结束后', options, 'onUpdate:value': changed }
    )
    await renderToString(app)
    const target = { value: 'home' }
    state.change({ target })
    expect(target.value).toBe('idle')
    expect(changed).toHaveBeenCalledWith('home')
    props.value = 'home'
    for (const value of ['home', 'close', 'missing']) {
      state.change({ target: { value } })
    }
    props.disabled = true
    state.change({ target: { value: 'idle' } })
    expect(changed).toHaveBeenCalledOnce()
  })
})
