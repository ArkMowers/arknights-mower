import { readFileSync } from 'node:fs'
import { describe, expect, it } from 'vitest'
import { routes } from './routes'
import { configurationTasks, settingsSections } from './configuration/catalog'

describe('backend page fallback contract', () => {
  it('serves tasks and Mower settings as two pages and keeps old addresses as redirects', () => {
    const children = routes[0].children
    const tasks = children.find((route) => route.name === 'tasks')
    const settings = children.find((route) => route.name === 'settings')
    expect(tasks.component).toBeTruthy()
    expect(settings.component).toBeTruthy()
    expect(tasks.meta.configurationPage).toBe('tasks')
    expect(settings.meta.configurationPage).toBe('settings')
    for (const [path, fallback] of [
      ['task-settings', '/tasks'],
      ['mowersettings', '/settings'],
      ['maasettings', '/tasks']
    ]) {
      const legacy = children.find((route) => route.path === path)
      expect(legacy.component).toBeUndefined()
      expect(legacy.redirect({ query: { token: 'demo' }, hash: '#mower-data' })).toEqual({
        path: '/settings/data',
        query: { token: 'demo' },
        hash: ''
      })
      expect(legacy.redirect({ query: { token: 'demo' }, hash: '' })).toEqual({
        path: fallback,
        query: { token: 'demo' },
        hash: ''
      })
    }
  })

  it('redirects the retired trading analysis page to the base report page', () => {
    const record = routes[0].children.find((route) => route.path === 'record')
    const legacy = record.children.find((route) => route.path === 'trading_analysis')
    expect(legacy.component).toBeUndefined()
    expect(legacy.redirect({ query: { token: 'demo' }, hash: '#order-distribution' })).toEqual({
      name: 'report',
      query: { token: 'demo' },
      hash: '#order-distribution'
    })
  })

  it('lists every production frontend route, including parent routes and each entry address', () => {
    const entries = {
      tasks: configurationTasks.map((task) => task.path),
      settings: settingsSections.map((section) => section.path)
    }
    const paths = new Set()
    function visit(records, parent = '') {
      for (const route of records) {
        if (route.path === '/:pathMatch(.*)') continue
        // 任务与设置分类使用可选的固定段，后端清单逐一列出这些地址。
        const own = route.path.replace(/\/:entry\([^)]*\)\?$/, '')
        const path = own.startsWith('/') ? own : `${parent}/${own}`
        const normalized = path.replace(/\/+/g, '/').replace(/\/$/, '') || '/'
        paths.add(normalized)
        for (const entry of own === route.path ? [] : entries[route.name])
          paths.add(`${normalized}/${entry}`)
        if (route.children) visit(route.children, normalized)
      }
    }
    visit(routes)
    const manifest = JSON.parse(
      readFileSync(new URL('../public/frontend-routes.json', import.meta.url), 'utf8')
    )
    expect(manifest.toSorted()).toEqual([...paths].toSorted())
  })

  it('accepts exactly the catalog entries as the optional segment of each page', () => {
    for (const [name, items] of [
      ['tasks', configurationTasks],
      ['settings', settingsSections]
    ]) {
      const route = routes[0].children.find((record) => record.name === name)
      expect(route.path).toBe(`${name}/:entry(${items.map((item) => item.path).join('|')})?`)
    }
  })
})
