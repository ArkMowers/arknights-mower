import { beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('vue-router', async (original) => {
  const router = await original()
  return { ...router, createWebHistory: () => router.createMemoryHistory() }
})

vi.mock('@/routes', async (original) => {
  const location = await original()
  function stubPages(records) {
    return records.map((record) => ({
      ...record,
      component: record.component ? { render: () => null } : undefined,
      children: record.children ? stubPages(record.children) : undefined
    }))
  }
  return { ...location, routes: stubPages(location.routes) }
})

describe('frontend navigation credentials', () => {
  let router

  beforeEach(async () => {
    vi.resetModules()
    router = (await import('./router')).default
  })

  it.each([
    ['/plan-editor', 'plan'],
    ['/settings', 'settings'],
    ['/settings/updates', 'settings'],
    ['/tasks', 'tasks'],
    ['/tasks/stage-plan', 'tasks'],
    ['/tasks/recruit', 'tasks'],
    ['/record/report', 'report'],
    ['/record/recruitment', 'recruitment']
  ])('keeps the session token when navigating to %s', async (path, name) => {
    await router.push('/?token=session-token')
    await router.push(path)

    expect(router.currentRoute.value).toMatchObject({
      path,
      name,
      query: { token: 'session-token' }
    })
  })

  it('redirects task-settings to the matching page while preserving its query', async () => {
    await router.push('/task-settings?token=session-token&view=details#mower-updates')
    expect(router.currentRoute.value).toMatchObject({
      path: '/settings/updates',
      name: 'settings',
      params: { entry: 'updates' },
      query: { token: 'session-token', view: 'details' },
      hash: ''
    })
    await router.push('/task-settings?token=session-token')
    expect(router.currentRoute.value).toMatchObject({ path: '/tasks', name: 'tasks' })
  })

  it('redirects the former recruitment settings link to its current task', async () => {
    await router.push('/?token=session-token')
    await router.push('/task-settings?view=overview#task-recruit')

    expect(router.currentRoute.value).toMatchObject({
      path: '/tasks/recruit',
      name: 'tasks',
      params: { entry: 'recruit' },
      query: { token: 'session-token', view: 'overview' },
      hash: ''
    })
  })

  it('redirects the old Mower settings address while retaining its session and target', async () => {
    await router.push('/?token=session-token')
    await router.push('/mowersettings?view=details#mower-updates')
    expect(router.currentRoute.value).toMatchObject({
      path: '/settings/updates',
      name: 'settings',
      query: { token: 'session-token', view: 'details' },
      hash: ''
    })
    await router.push('/mowersettings')
    expect(router.currentRoute.value).toMatchObject({ path: '/settings', name: 'settings' })
  })

  it('opens saved settings shortcuts of the former page at their new addresses', async () => {
    await router.push('/?token=session-token')
    await router.push('/settings#settings-stage-plan')
    expect(router.currentRoute.value).toMatchObject({
      path: '/tasks/stage-plan',
      query: { token: 'session-token' },
      hash: ''
    })
    await router.push('/settings#settings-device')
    expect(router.currentRoute.value).toMatchObject({ path: '/settings/device', hash: '' })
  })

  it('redirects a legacy settings fragment while already on a settings category', async () => {
    await router.push('/settings/device?token=session-token')
    await router.push('/settings?view=bookmarked#settings-stage-plan')

    expect(router.currentRoute.value).toMatchObject({
      path: '/tasks/stage-plan',
      query: { token: 'session-token', view: 'bookmarked' },
      hash: ''
    })
  })

  it('leaves unknown task and settings segments to the missing page', async () => {
    await router.push('/tasks/unknown')
    expect(router.currentRoute.value.matched.map((record) => record.path)).toEqual([
      '/:pathMatch(.*)'
    ])
  })

  it('keeps an explicit destination token and its other navigation fields', async () => {
    await router.push('/?token=session-token')
    await router.push('/mowersettings?token=destination-token&view=details#software-update')

    expect(router.currentRoute.value).toMatchObject({
      path: '/settings/updates',
      query: { token: 'destination-token', view: 'details' },
      hash: '#software-update'
    })
  })

  it('keeps destination query and fragment when inheriting the session token', async () => {
    await router.push('/?token=session-token&window_shell=1')
    await router.push('/mowersettings?view=details#software-update')

    expect(router.currentRoute.value.query).toEqual({
      token: 'session-token',
      window_shell: '1',
      view: 'details'
    })
    expect(router.currentRoute.value.hash).toBe('#software-update')
  })

  it('does not add credentials to navigation that started without a token', async () => {
    await router.push('/')
    await router.push('/mowersettings?view=details#software-update')

    expect(router.currentRoute.value.query).toEqual({ view: 'details' })
    expect(router.currentRoute.value.hash).toBe('#software-update')
  })

  it('retains the missing-page route and session token for an unknown page', async () => {
    await router.push('/?token=session-token')
    await router.push('/unknown-page')

    expect(router.currentRoute.value.path).toBe('/unknown-page')
    expect(router.currentRoute.value.query.token).toBe('session-token')
    expect(router.currentRoute.value.matched.map((record) => record.path)).toEqual([
      '/:pathMatch(.*)'
    ])
  })

  it('preserves the requested query when adding the session token', async () => {
    await router.push('/?token=demo&old=unused')
    await router.push('/mowersettings?section=accounts#income-settings')
    // 收益统计已并入数据与备份，旧锚点打开到其中的收益分组。
    expect(router.currentRoute.value.path).toBe('/settings/data')
    expect(router.currentRoute.value.hash).toBe('#income')
    expect(router.currentRoute.value.query).toEqual({
      token: 'demo',
      old: 'unused',
      section: 'accounts'
    })
  })

  it.each([
    ['#task-devices', '/settings/device'],
    ['#task-daily', '/tasks/skland'],
    ['#task-accounts', '/settings/accounts'],
    ['#task-maa', '/settings/maa']
  ])('opens legacy task settings %s at %s while retaining authentication', async (hash, path) => {
    await router.push('/?token=demo&old=unused')
    await router.push(`/maasettings?section=accounts${hash}`)
    expect(router.currentRoute.value.path).toBe(path)
    expect(router.currentRoute.value.query).toEqual({
      token: 'demo',
      old: 'unused',
      section: 'accounts'
    })
    expect(router.currentRoute.value.hash).toBe('')
  })
})
