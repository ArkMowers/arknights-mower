import { renderToString } from '@vue/server-renderer'
import { createSSRApp } from 'vue'
import { describe, expect, it } from 'vitest'
import ConfigurationSkeleton from './ConfigurationSkeleton.vue'
import TaskEditorLoading from './TaskEditorLoading.vue'

describe('任务配置和设置的骨架屏', () => {
  it('页面加载时画出与页面同一版面的骨架，读屏软件只读出说明', async () => {
    const html = await renderToString(
      createSSRApp(ConfigurationSkeleton, { label: '正在加载任务配置' })
    )
    expect(html).toContain('role="status"')
    expect(html).toContain('正在加载任务配置')
    expect(html).toContain('configuration-skeleton-main')
    expect(html).toContain('configuration-skeleton-aside')
    // 两组参数各三行，导航共十二行。
    expect(html.match(/class="configuration-skeleton-row"/g)).toHaveLength(6)
    expect(html.match(/class="configuration-skeleton-nav-row"/g)).toHaveLength(12)
  })

  it('一项任务或一个设置分类加载时画出参数组的形状', async () => {
    const html = await renderToString(createSSRApp(TaskEditorLoading, { label: '正在加载设置' }))
    expect(html).toContain('正在加载设置')
    expect(html).toContain('skeleton-card')
    expect(html.match(/class="task-editor-loading-row"/g)).toHaveLength(3)
  })
})
