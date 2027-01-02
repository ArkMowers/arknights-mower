import { describe, expect, it } from 'vitest'
import { createSSRApp, h } from 'vue'
import { renderToString } from 'vue/server-renderer'
import PageHeader from './PageHeader.vue'
import PageLayout from './PageLayout.vue'

function renderPage(props = {}) {
  return renderToString(
    createSSRApp({
      render: () =>
        h(PageLayout, props, {
          header: () =>
            h(PageHeader, null, {
              default: () => '基建报表',
              actions: () => h('button', '刷新基报数据')
            }),
          default: () => h('main', '每日收益')
        })
    })
  )
}

describe('shared page layout', () => {
  it('places the page title and its actions before the results', async () => {
    const html = await renderPage()
    expect(html.match(/<h1\b/g)).toHaveLength(1)
    expect(html).toMatch(/<h1[^>]*>.*基建报表.*<\/h1>.*刷新基报数据.*<\/header>.*每日收益/)
    expect(html).toContain('var(--content-width-default)')
  })

  it('places scope outside the heading and before actions', async () => {
    const html = await renderToString(
      createSSRApp({
        render: () =>
          h(PageHeader, null, {
            default: () => '回收站材料统计',
            context: () => '本月',
            actions: () => h('button', '导出 Excel')
          })
      })
    )
    expect(html).toMatch(/<h1[^>]*>.*回收站材料统计.*<\/h1>.*本月.*导出 Excel/)
  })

  it('lets a report choose a reading width without losing its header', async () => {
    const html = await renderPage({ maxWidth: '1280px' })
    expect(html).toContain('1280px')
    expect(html).not.toContain('var(--content-width-default)')
    expect(html).toContain('刷新基报数据')
  })

  it('keeps the standard header and reading width when the shell scrolls', async () => {
    const html = await renderPage({ parentScroll: true, maxWidth: 'var(--content-width-wide)' })
    expect(html).toContain('page--parent-scroll')
    expect(html).toContain('var(--content-width-wide)')
    expect(html).toContain('刷新基报数据')
    expect(html).toContain('每日收益')
  })

  it('adds breathing room for flat groups without changing the scroll owner', async () => {
    expect(await renderPage()).not.toContain('page--spacious')
    const html = await renderPage({ spacious: true, parentScroll: true })
    expect(html).toContain('page--spacious')
    expect(html).toContain('page--parent-scroll')
    expect(await renderPage({ spacious: true, fill: true })).not.toContain('page--spacious')
  })

  it('leaves the toolbar to the workspace when it fills the content area', async () => {
    const html = await renderPage({ fill: true })
    expect(html).toContain('每日收益')
    expect(html).not.toContain('<header')
    expect(html).not.toContain('刷新基报数据')
  })
})
