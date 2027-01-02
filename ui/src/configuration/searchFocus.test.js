import { describe, expect, it } from 'vitest'
import { findFocusRow, setSearchFocus, takeSearchFocus } from './searchFocus'

// 只有 querySelector、querySelectorAll 和 textContent 的简化节点：SettingsRow 的名称在
// .settings-row-label 中，自己排版的行用 data-settings-label 写出名称。
function row(label, extra = '') {
  const labelNode = { textContent: ` ${label} ` }
  return {
    textContent: `${label}${extra}`,
    querySelector: (selector) => (selector === '.settings-row-label' ? labelNode : null)
  }
}

describe('搜索结果指向的一行', () => {
  it('只在下一次打开分组时使用一次', () => {
    setSearchFocus({ to: '/settings/interface#appearance', focus: ' 界面缩放 ' })
    expect(takeSearchFocus('/settings/interface#appearance')).toBe('界面缩放')
    expect(takeSearchFocus('/settings/interface#appearance')).toBe('')
  })

  it('discards a row target when a different group opens', () => {
    setSearchFocus({ to: '/settings/interface#appearance', focus: '界面缩放' })
    expect(takeSearchFocus('/settings/network#proxy')).toBe('')
    expect(takeSearchFocus('/settings/interface#appearance')).toBe('')
  })

  it('先找名称相同的行，再找名称包含它的行，最后按整行的文字找', () => {
    const rows = [
      row('登录密码'),
      row('密码'),
      row('平滑滚动', '转动鼠标滚轮或页面定位时'),
      {
        dataset: { settingsLabel: '重启续接' },
        textContent: '重启续接 继续',
        querySelector: () => null
      }
    ]
    const group = { querySelectorAll: () => rows }
    expect(findFocusRow(group, '密码')).toBe(rows[1])
    expect(findFocusRow(group, '登录')).toBe(rows[0])
    expect(findFocusRow(group, '鼠标滚轮')).toBe(rows[2])
    expect(findFocusRow(group, '重启续接')).toBe(rows[3])
    expect(findFocusRow(group, '代理')).toBeNull()
    expect(findFocusRow(group, '')).toBeNull()
  })
})
