import { createSSRApp, h } from 'vue'
import { renderToString } from 'vue/server-renderer'
import { expect, it, vi } from 'vitest'

import ScreenshotPreviewImage from './ScreenshotPreviewImage.vue'

vi.mock('naive-ui', () => ({
  NIcon: () => h('i'),
  NImage: {
    props: ['renderToolbar'],
    setup: (props) => () =>
      h(
        'div',
        props.renderToolbar({
          nodes: {
            zoomIn: h('button', '放大'),
            download: h('button', '默认下载'),
            close: h('button', '关闭')
          }
        })
      )
  }
}))

it('offers a native download for the screenshot alongside the preview controls', async () => {
  const html = await renderToString(createSSRApp(ScreenshotPreviewImage, { src: 'blob:frame' }))

  expect(html).toMatch(/<a\b[^>]*href="blob:frame"[^>]*\sdownload(?=[\s=>])/)
  expect(html).toContain('data-tip="下载原图"')
  expect(html).not.toContain(' title=')
  expect(html).toContain('<button>放大</button>')
  expect(html).toContain('<button>关闭</button>')
  expect(html).not.toContain('默认下载')
})
