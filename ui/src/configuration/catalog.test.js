import { describe, expect, it } from 'vitest'
import {
  anchorVisible,
  canonicalShortcutKey,
  configurationContext,
  configurationEntry,
  configurationLocation,
  configurationPagePaths,
  configurationShortcuts,
  configurationTasks,
  findSection,
  findTask,
  resolveLegacyHash,
  searchConfiguration,
  sectionAvailability,
  settingsAnchorLocation,
  settingsGroups,
  settingsSections,
  taskGroups,
  updateAvailability
} from './catalog'

const direct = configurationContext(
  { runtime_platform: 'win32', web_access_editable: true },
  { updatesEnabled: true }
)
const managed = configurationContext(
  { runtime_platform: 'win32', manager_owned_device: true },
  { updatesEnabled: true }
)
const android = configurationContext({ runtime_platform: 'android' }, { updatesEnabled: true })
const relay = configurationContext(
  { runtime_platform: 'win32' },
  { relay: true, updatesEnabled: true }
)

describe('configuration catalog', () => {
  it('keeps tasks and Mower settings on separate pages with stable ids and unique addresses', () => {
    const ids = [...configurationTasks, ...settingsSections].map((entry) => entry.id)
    expect(new Set(ids).size).toBe(ids.length)
    expect(new Set(configurationPagePaths).size).toBe(configurationPagePaths.length)
    for (const task of configurationTasks) {
      expect(task.to).toBe(`/tasks/${task.path}`)
      expect(taskGroups.map((group) => group.id)).toContain(task.group)
    }
    for (const section of settingsSections) {
      expect(section.to).toBe(`/settings/${section.path}`)
      expect(settingsGroups.map((group) => group.id)).toContain(section.group)
      expect(section.anchors.length).toBeGreaterThan(0)
    }
    // 软件自身的设置不会出现在任务配置中，任务也不会出现在设置中。
    expect(configurationTasks.map((task) => task.title)).not.toContain('界面')
    expect(settingsSections.map((section) => section.title)).not.toContain('刷理智')
  })

  it('arranges ten settings categories by what people come to do', () => {
    expect(settingsGroups.map((group) => group.title)).toEqual([
      '连接与运行',
      '通知与外部服务',
      '界面与维护'
    ])
    expect(settingsSections.map((section) => section.shortTitle)).toEqual([
      '连接',
      'MAA',
      '运行',
      '通知',
      '账号',
      '网络',
      '界面',
      '更新',
      '数据',
      '高级'
    ])
    const titles = (group) =>
      settingsSections.filter((section) => section.group === group).map((section) => section.id)
    expect(titles('run')).toEqual(['device', 'maa', 'intervals'])
    expect(titles('reach')).toEqual(['mower-notifications', 'accounts', 'network'])
    expect(titles('app')).toEqual(['mower-interface', 'mower-updates', 'mower-data', 'runtime'])
  })

  it('gives every group inside a category its own anchor without clashing with entry ids', () => {
    const anchors = settingsSections.flatMap((section) => section.anchors.map((item) => item.id))
    expect(new Set(anchors).size).toBe(anchors.length)
    const entryIds = new Set([...configurationTasks, ...settingsSections].map((entry) => entry.id))
    for (const anchor of anchors) expect(entryIds.has(anchor)).toBe(false)
  })

  it('groups tasks by the rhythm in which Mower runs them', () => {
    expect(taskGroups.map((group) => group.title)).toEqual([
      '基建运转',
      '每日事项',
      '定期任务',
      '空闲时段'
    ])
    const titles = (group) =>
      configurationTasks.filter((task) => task.group === group).map((task) => task.title)
    expect(titles('base')).toEqual([
      '跑单',
      '线索搜集与交流',
      '信用商店购物',
      '加工站合成',
      '技能专精',
      '自动救急'
    ])
    // 每日事项正是运行日志“今日任务”中有游戏日记录的七项任务。
    expect(titles('daily')).toEqual([
      '森空岛签到',
      '活动签到',
      '领取邮件',
      '访问好友',
      '信用作战',
      'MAA 领取奖励',
      '读取基报'
    ])
    expect(titles('periodic')).toEqual([
      '刷理智',
      '活动商店兑换',
      '公开招募',
      '自动切换信赖',
      '仓库物品混合读取'
    ])
    expect(titles('idle')).toEqual(['空闲长任务'])
    for (const group of taskGroups) expect(group.rhythm).toBeTruthy()
  })

  it('links tasks to the pages that hold their related configuration', () => {
    const paths = new Set(configurationPagePaths)
    for (const task of configurationTasks) {
      for (const item of task.related ?? []) {
        const [path] = item.to.split('#')
        if (path.startsWith('/tasks') || path.startsWith('/settings')) {
          expect(paths.has(path)).toBe(true)
        }
        expect(item.description).toBeTruthy()
      }
    }
    expect(findTask('training').related.filter((item) => item.primary)).toEqual([
      expect.objectContaining({ to: '/mastery-recommendation' })
    ])
    expect(findTask('base').related.filter((item) => item.primary)).toEqual([
      expect.objectContaining({ to: '/rescue-plan-editor' })
    ])
  })

  it('finds entries by id, address segment or former editor id', () => {
    expect(findTask('base').title).toBe('自动救急')
    expect(findTask('rescue').id).toBe('base')
    expect(findTask('credit').id).toBe('visit')
    expect(findTask('daily').id).toBe('skland')
    expect(findTask('device')).toBeNull()
    expect(findSection('idle').id).toBe('intervals')
    expect(findSection('run').id).toBe('intervals')
    expect(findSection('data').id).toBe('mower-data')
    expect(findSection('mower-profiles').id).toBe('mower-data')
    expect(findSection('window').id).toBe('mower-interface')
    expect(findSection('stage-plan')).toBeNull()
    expect(configurationEntry('unknown')).toBeNull()
    expect(configurationLocation('stage-plan')).toBe('/tasks/stage-plan')
    expect(configurationLocation('device')).toBe('/settings/device')
    // 合并进其他分类的旧标识直接打开到它现在所在的分组。
    expect(configurationLocation('assistant')).toBe('/settings/accounts#ai')
    expect(configurationLocation('income')).toBe('/settings/data#income')
    expect(configurationLocation('log-display')).toBe('/settings/interface#log')
    expect(configurationLocation('idle')).toBe('/settings/run#idle')
    expect(settingsAnchorLocation('accounts', 'skland-accounts')).toBe(
      '/settings/accounts#skland-accounts'
    )
  })

  it('resolves links saved for the former settings page', () => {
    expect(resolveLegacyHash('#settings-stage-plan')).toEqual({
      path: '/tasks/stage-plan',
      hash: ''
    })
    expect(resolveLegacyHash('#settings-mower-updates')).toEqual({
      path: '/settings/updates',
      hash: ''
    })
    expect(resolveLegacyHash('#settings-idle')).toEqual({ path: '/settings/run', hash: '#idle' })
    expect(resolveLegacyHash('#settings-mower-profiles')).toEqual({
      path: '/settings/data',
      hash: '#profiles'
    })
    expect(resolveLegacyHash('#task-devices')).toEqual({ path: '/settings/device', hash: '' })
    expect(resolveLegacyHash('#task-daily')).toEqual({ path: '/tasks/skland', hash: '' })
    expect(resolveLegacyHash('#task-long')).toEqual({ path: '/tasks/long', hash: '' })
    expect(resolveLegacyHash('#task-accounts')).toEqual({ path: '/settings/accounts', hash: '' })
    expect(resolveLegacyHash('#income-settings')).toEqual({
      path: '/settings/data',
      hash: '#income'
    })
    expect(resolveLegacyHash('#window-settings')).toEqual({
      path: '/settings/interface',
      hash: '#window'
    })
    expect(resolveLegacyHash('#web-access-settings')).toEqual({
      path: '/settings/network',
      hash: '#access'
    })
    // 分类内部的分组和卡片保留锚点，打开分类后再定位。
    expect(resolveLegacyHash('#software-update-manual')).toEqual({
      path: '/settings/updates',
      hash: '#software-update-manual'
    })
    expect(resolveLegacyHash('#proxy')).toEqual({ path: '/settings/network', hash: '#proxy' })
    // MAA 更新属于 MAA 分类。
    expect(resolveLegacyHash('#maa-update')).toEqual({ path: '/settings/maa', hash: '#maa-update' })
    expect(resolveLegacyHash('#mower-data')).toEqual({ path: '/settings/data', hash: '' })
    expect(resolveLegacyHash('#task-queue')).toBeNull()
    expect(resolveLegacyHash('#settings-unknown')).toBeNull()
    expect(resolveLegacyHash('#constructor')).toBeNull()
    expect(resolveLegacyHash('#__proto__')).toBeNull()
    expect(resolveLegacyHash('')).toBeNull()
  })

  it('searches both pages down to the group that holds a setting', () => {
    const results = searchConfiguration('理智药', direct)
    expect(results.map((result) => result.id)).toContain('stage-plan')
    expect(results.find((result) => result.id === 'stage-plan').place).toBe('任务配置 · 定期任务')
    // 查询命中设置项的名称或别名时列出这些项，打开后标出那一行。
    expect(searchConfiguration('托盘', direct)).toEqual([
      expect.objectContaining({
        id: 'mower-interface#window:使用托盘图标',
        kind: 'row',
        icon: 'mower-interface',
        title: '使用托盘图标',
        place: '设置 · 界面 › 桌面窗口',
        to: '/settings/interface#window',
        focus: '使用托盘图标'
      }),
      expect.objectContaining({ kind: 'row', title: '点击关闭按钮时', focus: '点击关闭按钮时' })
    ])
    // 分类本身匹配时先列出分类，再列出其中匹配的分组。
    const notifications = searchConfiguration('邮件', direct).filter(
      (result) => result.kind !== 'task'
    )
    expect(notifications[0]).toMatchObject({ id: 'mower-notifications', kind: 'section' })
    expect(notifications.map((result) => result.to)).toContain('/settings/notifications#sender')
    // 多个关键词都要命中；常用别名与正式名称等价。
    expect(searchConfiguration('公招 五星', direct).map((result) => result.id)).toEqual(['recruit'])
    expect(searchConfiguration('肉鸽', direct).map((result) => result.id)).toEqual(['long'])
    expect(
      searchConfiguration('MAA 更新', direct)
        .filter((result) => result.kind === 'group')
        .map((result) => [result.place, result.to])
    ).toEqual([['设置 · MAA', '/settings/maa#maa-update']])
    expect(searchConfiguration('   ', direct)).toEqual([])
    // 当前运行环境中没有的分组不出现在结果中。
    expect(searchConfiguration('托盘', android)).toEqual([])
    expect(searchConfiguration('重启续接', relay)).toEqual([])
    expect(searchConfiguration('重启续接', direct).map((result) => result.to)).toEqual([
      '/settings/run#process'
    ])
  })

  it.each([
    ['重启续接', '保留任务队列'],
    ['重启 Mower 进程', '重置运行缓存'],
    ['结束 Mower 进程', '关闭当前实例']
  ])('搜索进程操作 %s 或当前行名时都定位到同一行', (action, label) => {
    for (const query of [action, label]) {
      expect(searchConfiguration(query, direct)).toContainEqual(
        expect.objectContaining({ title: label, focus: label, to: '/settings/run#process' })
      )
      expect(searchConfiguration(query, relay)).toEqual([])
      expect(searchConfiguration(query, android)).toEqual([])
    }
  })

  it.each([
    ['发送测试邮件', '发件测试', '/settings/notifications#sender'],
    ['测试账号', '登录验证', '/settings/accounts#skland-accounts'],
    ['立即同步', '手动同步', '/settings/accounts#yituliu'],
    ['测试连接', 'GitHub 连接', '/settings/network#proxy'],
    ['Token 权限设置', 'GitHub Token', '/settings/network#proxy']
  ])('搜索操作名 %s 仍能定位到对应设置行', (query, label, to) => {
    expect(searchConfiguration(query, direct)).toContainEqual(
      expect.objectContaining({ title: label, focus: label, to })
    )
  })

  it('搜索监听地址能找到桌面实例的直连说明', () => {
    expect(searchConfiguration('监听地址', direct)).toContainEqual(
      expect.objectContaining({ title: '访问端口与 Token', to: '/settings/network#access' })
    )
    expect(searchConfiguration('监听地址', android)).toEqual([])
  })

  it('checks availability for the current instance even after a matching row was found', () => {
    const query = '恢复当前配置'
    const rows = searchConfiguration(query, direct)
    expect(rows).toEqual([
      expect.objectContaining({
        kind: 'row',
        to: '/settings/data#backup',
        focus: query
      })
    ])
    expect(searchConfiguration(query, relay)).toEqual([
      expect.objectContaining({
        kind: 'group',
        to: '/settings/data#backup',
        title: '完整备份与恢复'
      })
    ])
    expect(searchConfiguration(query, managed)).toEqual([])
    expect(searchConfiguration(query, direct)).toEqual(rows)
  })

  it('keeps aliases, compatibility characters and word boundaries across queries', () => {
    expect(searchConfiguration('　ＭａＡ　更新 ', direct)).toEqual(
      searchConfiguration('maa 更新', direct)
    )
    expect(searchConfiguration('五星  公招', direct).map(({ id }) => id)).toEqual(['recruit'])
    expect(searchConfiguration('五星+公招', direct)).toEqual([])
    expect(searchConfiguration('触摸', direct)).toEqual(searchConfiguration('触控', direct))
    expect(searchConfiguration('　\n', direct)).toEqual([])
  })

  it('points every searchable group at an anchor that a settings component renders', () => {
    const sources = Object.values({
      ...import.meta.glob('./sections/*.vue', { query: '?raw', import: 'default', eager: true }),
      ...import.meta.glob('../components/*.vue', { query: '?raw', import: 'default', eager: true })
    }).join('\n')
    for (const section of settingsSections) {
      for (const anchor of section.anchors) {
        expect(sources, `${section.id}#${anchor.id}`).toMatch(
          new RegExp(`(anchor|id)="${anchor.id}"|:id="[^"]*'${anchor.id}'`)
        )
      }
    }
  })

  it.each([
    ['自动开始', '/settings/run#start'],
    ['关闭模拟器', '/settings/run#idle'],
    ['返回设备桌面', '/settings/run#idle'],
    ['返回首页', '/settings/run#idle'],
    ['截图最短间隔', '/settings/advanced#capture-timing'],
    ['截图与触控', '/settings/device#capture'],
    ['MAA 目录', '/settings/maa#maa-connection'],
    ['下载代理站点', '/settings/network#proxy'],
    ['报错归档空间上限', '/settings/data#storage'],
    ['完整备份', '/settings/data#backup'],
    ['仓库历史', '/settings/data#depot-history'],
    ['本地资源包', '/settings/updates#resource-update']
  ])('omits the unavailable group found by %s in a managed instance', (query, to) => {
    const locations = (context) => searchConfiguration(query, context).map((result) => result.to)
    expect(locations(direct)).toContain(to)
    expect(locations(managed)).not.toContain(to)
  })

  it('retains rendered managed groups and exposes maintenance groups when allowed', () => {
    const extra = configurationContext(
      { manager_owned_device: true, extra_settings_visible: true, web_access_editable: true },
      { updatesEnabled: true }
    )
    expect(searchConfiguration('等待场景网络自适应', managed).map(({ to }) => to)).toContain(
      '/settings/advanced#waiting'
    )
    expect(searchConfiguration('MAA 更新', managed).map(({ to }) => to)).toContain(
      '/settings/maa#maa-update'
    )
    expect(searchConfiguration('仓库历史', extra).map(({ to }) => to)).toContain(
      '/settings/data#depot-history'
    )
    expect(searchConfiguration('访问端口', extra).map(({ to }) => to)).toContain(
      '/settings/network#access'
    )
  })

  it('omits unavailable Android and relay groups while retaining their settings categories', () => {
    expect(searchConfiguration('截图与触控', android).map(({ to }) => to)).not.toContain(
      '/settings/device#capture'
    )
    expect(searchConfiguration('访问端口', android).map(({ to }) => to)).not.toContain(
      '/settings/network#access'
    )
    const relayWithAccess = { ...relay, webAccessEditable: true }
    expect(searchConfiguration('中转凭据', direct).map(({ to }) => to)).toContain(
      '/settings/network#relay'
    )
    expect(searchConfiguration('中转凭据', relayWithAccess).map(({ to }) => to)).not.toContain(
      '/settings/network#relay'
    )
    expect(searchConfiguration('访问端口', relayWithAccess).map(({ to }) => to)).toContain(
      '/settings/network#access'
    )
    const updates = searchConfiguration('更新', relay).map(({ to }) => to)
    expect(updates).toContain('/settings/updates')
    expect(updates).not.toContain('/settings/updates#software-update')
    expect(updates).not.toContain('/settings/updates#resource-update')
  })

  it('shows desktop-only groups only where they apply', () => {
    const anchor = (section, id) =>
      settingsSections.find((item) => item.id === section).anchors.find((item) => item.id === id)
    expect(anchorVisible(anchor('mower-interface', 'window'), direct)).toBe(true)
    expect(anchorVisible(anchor('mower-interface', 'window'), android)).toBe(false)
    expect(anchorVisible(anchor('intervals', 'process'), relay)).toBe(false)
    expect(anchorVisible(anchor('intervals', 'rhythm'), android)).toBe(true)
  })

  it('explains settings owned by the instance manager instead of hiding them', () => {
    expect(sectionAvailability('device', direct)).toEqual({ editable: true, note: '' })
    expect(sectionAvailability('device', managed)).toMatchObject({ editable: false })
    expect(sectionAvailability('device', managed).note).toContain('多开管理器')
    expect(sectionAvailability('runtime', managed)).toMatchObject({ editable: true })
    expect(sectionAvailability('mower-updates', managed).note).toContain('多开管理器')
    expect(sectionAvailability('mower-updates', relay).note).toContain('远程访问')
    // MAA 分类中的 MAA 更新使用同一条件，并说明不能更新的是 MAA。
    expect(updateAvailability(direct, 'MAA')).toEqual({ editable: true, note: '' })
    expect(updateAvailability(managed, 'MAA').note).toContain('多开管理器')
    expect(updateAvailability(relay, 'MAA').note).toContain('远程访问')
    expect(updateAvailability(configurationContext({ runtime_platform: 'win32' }), 'MAA')).toEqual({
      editable: false,
      note: '当前运行方式不支持更新 MAA。'
    })
    expect(
      sectionAvailability(
        'network',
        configurationContext({ runtime_platform: 'win32', manager_owned_device: true })
      )
    ).toMatchObject({ editable: false })
  })

  it('offers every task and settings category as a sidebar shortcut with its former key', () => {
    const shortcuts = configurationShortcuts()
    expect(shortcuts.find((item) => item.key === 'settings-stage-plan')).toMatchObject({
      title: '刷理智',
      to: '/tasks/stage-plan'
    })
    expect(shortcuts.find((item) => item.key === 'settings-device')).toMatchObject({
      to: '/settings/device'
    })
    // 名称单独出现在侧栏时容易与其他页面混淆的分类使用完整名称。
    expect(shortcuts.find((item) => item.key === 'settings-mower-interface')).toMatchObject({
      title: '界面设置',
      to: '/settings/interface'
    })
    expect(shortcuts.find((item) => item.key === 'settings-intervals')).toMatchObject({
      title: '运行设置',
      to: '/settings/run'
    })
  })

  it('maps saved shortcuts of merged categories to the category that now holds them', () => {
    expect(canonicalShortcutKey('settings-mower-profiles')).toBe('settings-mower-data')
    expect(canonicalShortcutKey('settings-idle')).toBe('settings-intervals')
    expect(canonicalShortcutKey('settings-assistant')).toBe('settings-accounts')
    expect(canonicalShortcutKey('settings-credit')).toBe('settings-visit')
    expect(canonicalShortcutKey('settings-device')).toBe('settings-device')
    expect(canonicalShortcutKey('settings-unknown')).toBe('settings-unknown')
    expect(canonicalShortcutKey('log')).toBe('log')
  })

  it.each(['圣诞节装饰', '圣诞帽', '灯串', '平安夜', '万圣节装饰'])(
    'locates holiday preferences by %s',
    (query) => {
      expect(searchConfiguration(query, direct).map(({ to }) => to)).toContain(
        '/settings/interface#decoration'
      )
    }
  )

  it('lists a single setting named by the query and keeps whole groups for group names', () => {
    const rows = searchConfiguration('界面缩放').filter((result) => result.kind === 'row')
    expect(rows).toContainEqual(
      expect.objectContaining({
        title: '界面缩放',
        to: '/settings/interface#theme',
        place: '设置 · 界面 › 主题与缩放',
        focus: '界面缩放'
      })
    )
    const groups = searchConfiguration('主题与缩放')
    expect(groups).toContainEqual(
      expect.objectContaining({
        kind: 'group',
        title: '主题与缩放',
        to: '/settings/interface#theme'
      })
    )
    expect(groups.some((result) => result.kind === 'row')).toBe(false)
  })
})
