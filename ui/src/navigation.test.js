import { describe, expect, it } from 'vitest'
import {
  mobileTabItems,
  mobileTabs,
  navigationItems,
  navigationSections,
  settingsShortcuts,
  sidebarNavigationItems
} from './navigation'
import { routes } from './routes'
import { configurationIcons } from './configuration/icons'
import SettingsOutline from '@vicons/ionicons5/es/SettingsOutline'

// Production page paths exclude the catch-all; a page's optional entry segment keeps its base path.
function pagePaths(records, parent = '') {
  const paths = []
  for (const route of records) {
    const own = route.path.replace(/\/:entry\([^)]*\)\?$/, '')
    if (own.includes(':')) continue
    const path = own.startsWith('/') ? own : `${parent}/${own}`
    const normalized = path.replace(/\/+/g, '/').replace(/\/$/, '') || '/'
    if (route.component) paths.push(normalized)
    if (route.children) paths.push(...pagePaths(route.children, normalized))
  }
  return paths
}

const internalItems = navigationItems.filter((item) => item.to)
const externalItems = navigationItems.filter((item) => item.href)

describe('[INV-UI-04] Single Navigation Definition', () => {
  it('lists every production page route exactly once', () => {
    expect(internalItems.map((item) => item.to).toSorted()).toEqual(pagePaths(routes).toSorted())
  })

  it('gives every entry a unique key, a label, an icon and exactly one target', () => {
    const keys = navigationItems.map((item) => item.key)
    expect(new Set(keys).size).toBe(keys.length)
    for (const item of navigationItems) {
      expect(item.label, item.key).toBeTruthy()
      expect(item.icon, item.key).toBeTruthy()
      expect(Boolean(item.to) !== Boolean(item.href), item.key).toBe(true)
    }
  })

  it('titles every section, including the daily task pages', () => {
    expect(navigationSections.length).toBeGreaterThan(1)
    for (const section of navigationSections) {
      expect(section.title, section.key).toBeTruthy()
      expect(section.items.length, section.key).toBeGreaterThan(0)
    }
    expect(navigationSections.find((section) => section.key === 'daily')).toMatchObject({
      title: '常用',
      items: [
        { key: 'log' },
        { key: 'tasks', label: '任务配置', to: '/tasks', activeOnSubpages: true },
        { key: 'plan' },
        { key: 'rescue-plan' },
        { key: 'mastery' }
      ]
    })
  })

  it('hides the rescue page from the sidebar and keeps one settings entry in the footer', () => {
    expect(sidebarNavigationItems.map((item) => item.key)).not.toContain('mower-settings')
    expect(sidebarNavigationItems.map((item) => item.key)).not.toContain('rescue-plan')
    const settings = navigationItems.find((item) => item.key === 'task-settings')
    expect(settings).toMatchObject({
      label: '设置',
      to: '/settings',
      activeOnSubpages: true,
      footer: true
    })
    expect(settings.icon).toBe(SettingsOutline)
    expect(settings.shortLabel).toBe('设置')
    // 设置与业务页面分开，固定在侧栏底部的 AI 助手下方。
    expect(sidebarNavigationItems.filter((item) => item.footer).map((item) => item.key)).toEqual([
      'chat',
      'task-settings'
    ])
    expect(navigationSections.some((section) => section.items.some((item) => item.footer))).toBe(
      false
    )
    expect(mobileTabs.some((item) => item.key === 'mower-settings')).toBe(false)
  })

  it('opens task and settings shortcuts at their own addresses with their own icons', () => {
    const shortcuts = settingsShortcuts()
    expect(shortcuts.find((item) => item.key === 'settings-long')).toMatchObject({
      label: '空闲长任务',
      to: '/tasks/long',
      icon: configurationIcons.long
    })
    expect(shortcuts.find((item) => item.key === 'settings-device')).toMatchObject({
      label: '连接与启动',
      to: '/settings/device',
      icon: configurationIcons.device
    })
    expect(new Set(shortcuts.map((item) => item.key)).size).toBe(shortcuts.length)
  })

  it('opens external entries over canonical https URLs only', () => {
    expect(externalItems.length).toBeGreaterThan(0)
    for (const item of externalItems) {
      const url = new URL(item.href)
      expect(url.protocol, item.key).toBe('https:')
      expect(url.href, item.key).toBe(item.href)
    }
  })

  it('builds direct tabs and section pickers from the shared navigation definition', () => {
    expect(mobileTabs).toHaveLength(6)
    for (const tab of mobileTabs) {
      expect([...internalItems, ...navigationSections], tab.key).toContain(tab)
      expect(tab.shortLabel, tab.key).toBeTruthy()
    }
    expect(mobileTabs.map((tab) => tab.shortLabel)).toEqual([
      '任务',
      '排班',
      '养成',
      '日志',
      '报表',
      '基建技能'
    ])
    expect(mobileTabs.find((tab) => tab.key === 'tasks')).toMatchObject({
      label: '任务配置',
      to: '/tasks'
    })
    // 设置使用频率较低，放在“更多”中。
    expect(mobileTabs.some((tab) => tab.key === 'task-settings')).toBe(false)
  })

  it('groups scheduling routes for highlighting while the plan tab opens its direct route', () => {
    const plan = mobileTabs.find((tab) => tab.key === 'plan')
    const tasks = mobileTabs.find((tab) => tab.key === 'tasks')
    expect(plan.to).toBe('/plan-editor')
    expect(plan.items).toBeUndefined()
    expect(mobileTabItems(plan).map((item) => item.to)).toEqual([
      '/plan-editor',
      '/rescue-plan-editor'
    ])
    expect(mobileTabItems(tasks).map((item) => item.to)).toEqual(['/tasks'])
    expect(internalItems.some((item) => item.to === '/maasettings')).toBe(false)
    const pages = mobileTabs.flatMap(mobileTabItems)
    expect(new Set(pages).size).toBe(pages.length)
  })

  it('opens every report from a section picker without assigning the group a page route', () => {
    const tab = mobileTabs.find((item) => item.key === 'reports')
    expect(tab).toBe(navigationSections.find((section) => section.key === 'reports'))
    expect(tab.to).toBeUndefined()
    expect(mobileTabItems(tab).map((item) => item.to)).toEqual([
      '/record/line',
      '/record/pie',
      '/record/report',
      '/record/depot',
      '/record/recruitment',
      '/record/recycling',
      '/record/log-schedule',
      '/record/skland'
    ])
  })

  it('keeps every data page together under 数据报表', () => {
    const reports = navigationSections.find((section) => section.title === '数据报表')
    expect(reports.items.map((item) => item.to)).toEqual([
      '/record/line',
      '/record/pie',
      '/record/report',
      '/record/depot',
      '/record/recruitment',
      '/record/recycling',
      '/record/log-schedule',
      '/record/skland'
    ])
    expect(navigationSections.some((section) => section.title === '数据工具')).toBe(false)
  })
})
