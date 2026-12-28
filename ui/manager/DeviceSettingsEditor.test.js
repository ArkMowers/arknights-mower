import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { effectScope } from 'vue'
import DeviceSettingsEditor from './DeviceSettingsEditor.vue'

const hooks = vi.hoisted(() => ({ mounted: [], unmounted: [] }))
vi.mock('vue', async (original) => ({
  ...(await original()),
  useSSRContext: () => ({ modules: new Set() }),
  onMounted: (callback) => hooks.mounted.push(callback),
  onUnmounted: (callback) => hooks.unmounted.push(callback)
}))

let scope, component, api, emit, original
const target = { name: 'first', path: '/first' }
beforeEach(async () => {
  hooks.mounted = []
  hooks.unmounted = []
  original = {
    device: {
      preset_id: 'manual.other',
      installation_path: '/saved',
      manager_path: '/saved/tool',
      adb_path: '/saved/adb',
      config_path: '',
      instance_id: '0',
      instance_name: 'first',
      game_package: 'com.hypergryph.arknights',
      screenshot_backend: 'droidcast',
      touch_backend: 'scrcpy',
      last_serial: 'saved',
      mumu_manual_serial: '',
      mumu_app_index: null,
      mumu_created_timestamp: '',
      instance_uuid: 'saved-uuid',
      topology_fingerprint: 'saved-fingerprint'
    },
    custom_screenshot: { command: 'saved-command' },
    waiting_scene: {
      CONNECTING: [1, 10],
      UNKNOWN: [1, 10],
      LOADING: [2, 30],
      LOGIN_LOADING: [3, 10],
      LOGIN_MAIN_NOENTRY: [3, 10],
      OPERATOR_ONGOING: [10, 30]
    },
    performance_mode: 'high'
  }
  api = {
    get_device_settings: vi.fn(async () => ({
      values: original,
      fields: [
        {
          key: 'device.preset_id',
          group: '设备',
          kind: 'select',
          options: [['manual.other', '其他模拟器']]
        },
        { key: 'device.installation_path', group: '设备', kind: 'directory' },
        { key: 'device.manager_path', group: '设备', kind: 'file' },
        { key: 'device.adb_path', group: '设备', kind: 'file' },
        { key: 'device.config_path', group: '设备', kind: 'file' },
        { key: 'device.instance_id', group: '设备', kind: 'text' },
        { key: 'device.instance_name', group: '设备', kind: 'text' },
        {
          key: 'device.game_package',
          group: '模拟器与设备',
          kind: 'select',
          options: [
            ['com.hypergryph.arknights', '官服'],
            ['com.hypergryph.arknights.bilibili', 'Bilibili 服']
          ]
        },
        { key: 'device.screenshot_backend', group: '截图', kind: 'select' },
        { key: 'device.touch_backend', group: '截图', kind: 'select' },
        { key: 'device.last_serial', group: '设备', kind: 'text' },
        { key: 'device.mumu_app_index', group: '设备', kind: 'integer', nullable: true },
        { key: 'device.mumu_manual_serial', group: '设备', kind: 'text' },
        { key: 'device.mumu_created_timestamp', group: '设备', kind: 'text', read_only: true },
        { key: 'device.instance_uuid', group: '设备', kind: 'text', read_only: true },
        { key: 'device.topology_fingerprint', group: '设备', kind: 'text', read_only: true },
        { key: 'custom_screenshot.command', group: '截图', kind: 'text' },
        { key: 'performance_mode', group: '性能', kind: 'select' },
        {
          key: 'waiting_scene',
          group: '运行参数',
          kind: 'waiting_scene',
          scenes: [['LOADING', '加载中']]
        }
      ]
    })),
    update_device_settings: vi.fn(async () => ({ ok: true })),
    discover_device_settings: vi.fn(async () => ({
      candidates: [{ key: 'chosen', binding: { last_serial: 'unverified' } }]
    })),
    select_device_path: vi.fn(async () => '/chosen')
  }
  emit = vi.fn()
  scope = effectScope()
  component = scope.run(() =>
    DeviceSettingsEditor.setup({ api, idx: 0, target }, { expose() {}, emit })
  )
  await Promise.all(hooks.mounted.map((callback) => callback()))
})
afterEach(() => {
  hooks.unmounted.forEach((callback) => callback())
  scope.stop()
})

it('confirms a per-instance manual MuMu address before saving', async () => {
  component.draft.value['device.preset_id'] = 'windows.mumu12'
  component.initial.value['device.preset_id'] = 'windows.mumu12'
  component.draft.value['device.mumu_manual_serial'] = ''
  component.initial.value['device.mumu_manual_serial'] = ''
  component.edit('device.mumu_manual_serial', '127.0.0.1:16384')
  await component.save()
  expect(api.update_device_settings).not.toHaveBeenCalled()
  expect(component.manualConfirmation.value).not.toBeNull()
  await component.confirmManual()
  expect(api.update_device_settings).toHaveBeenCalledOnce()
  expect(api.update_device_settings.mock.calls[0][1]['device.mumu_manual_serial']).toBe(
    '127.0.0.1:16384'
  )
})

it('requires a fresh confirmation if the manual MuMu address changes', async () => {
  component.draft.value['device.preset_id'] = 'windows.mumu12'
  component.initial.value['device.preset_id'] = 'windows.mumu12'
  component.edit('device.mumu_manual_serial', '127.0.0.1:16384')
  await component.save()
  component.edit('device.mumu_manual_serial', '127.0.0.1:16448')
  await component.confirmManual()
  expect(api.update_device_settings).not.toHaveBeenCalled()
  expect(component.error.value).toContain('重新确认')
})

it('keeps a slow device-settings save pending until the manager responds', async () => {
  vi.useFakeTimers()
  let finish
  api.update_device_settings.mockImplementation(() => new Promise((resolve) => (finish = resolve)))
  component.edit('custom_screenshot.command', 'slow-save')
  const saving = component.save()
  await vi.advanceTimersByTimeAsync(16000)
  expect(component.pending.value).toBe(true)
  expect(component.saving.value).toBe(true)
  expect(component.connectionStatus.value).toBe('尚未检测')
  expect(component.detecting.value).toBe(false)
  expect(component.testing.value).toBe(false)
  expect(component.error.value).toBe('')
  finish({ ok: true })
  await saving
  expect(component.saving.value).toBe(false)
  expect(emit).toHaveBeenCalledWith('saved')
  vi.useRealTimers()
})

it('keeps detected identity metadata out of manual edits', () => {
  component.edit('device.instance_uuid', 'forged')
  component.edit('device.topology_fingerprint', 'forged')
  component.edit('device.mumu_created_timestamp', 'forged')
  expect(component.changes.value).toEqual({})
})

it('submits only edited settings with the captured instance and original values', async () => {
  component.edit('custom_screenshot.command', 'new-command')
  component.edit('performance_mode', 'low')
  await component.save()
  expect(api.update_device_settings).toHaveBeenCalledExactlyOnceWith(
    0,
    { 'custom_screenshot.command': 'new-command', performance_mode: 'low' },
    target,
    original
  )
  expect(original.custom_screenshot.command).toBe('saved-command')
  expect(emit).toHaveBeenCalledWith('saved')
})

it('couples MuMu capture and touch and preserves the draft on a rejected save', async () => {
  component.edit('device.screenshot_backend', 'mumu_ipc')
  expect(component.changes.value).toEqual({
    'device.screenshot_backend': 'mumu_ipc',
    'device.touch_backend': 'mumu_ipc'
  })
  api.update_device_settings.mockRejectedValue(new Error('实例进程运行期间不能修改配置'))
  await component.save()
  expect(component.error.value).toContain('实例进程运行')
  expect(component.draft.value['device.screenshot_backend']).toBe('mumu_ipc')
  expect(emit).not.toHaveBeenCalled()
})

it('does not save on discovery or candidate selection and clears an unverified endpoint', async () => {
  await component.detect()
  component.selectCandidate('chosen')
  expect(component.draft.value['device.last_serial']).toBe('')
  expect(api.update_device_settings).not.toHaveBeenCalled()
})

function airResult(overrides = {}) {
  return {
    kind: 'preflight',
    preset_id: 'macos.bluestacks_air',
    host_platform: 'macos',
    ok: true,
    status: 'ready',
    serial: '127.0.0.1:5555',
    adb_path: '/Applications/BlueStacks.app/Contents/MacOS/hd-adb',
    game_package: 'com.hypergryph.arknights.bilibili',
    candidates: [{ serial: '127.0.0.1:5555', state: 'device' }],
    guidance: '请手动打开 BlueStacks Air 并启用 ADB。',
    profile_patch: {
      preset_id: 'macos.bluestacks_air',
      installation_path: '/Applications/BlueStacks.app',
      manager_path: '',
      config_path: '',
      instance_id: '',
      instance_name: '',
      instance_uuid: '',
      topology_fingerprint: ''
    },
    ...overrides
  }
}

it('labels Air ADB candidates and saves only the explicitly selected address', async () => {
  api.discover_device_settings.mockResolvedValue(airResult())
  await component.detect()
  expect(component.changes.value).toEqual({})
  expect(api.update_device_settings).not.toHaveBeenCalled()

  component.selectCandidate('127.0.0.1:5555')
  expect(component.connectionStatus.value).toBe('已选择，未测试连接')
  expect(component.draft.value).toMatchObject({
    'device.preset_id': 'macos.bluestacks_air',
    'device.installation_path': '/Applications/BlueStacks.app',
    'device.adb_path': '/Applications/BlueStacks.app/Contents/MacOS/hd-adb',
    'device.manager_path': '',
    'device.config_path': '',
    'device.instance_id': '',
    'device.instance_name': '',
    'device.instance_uuid': '',
    'device.topology_fingerprint': '',
    'device.last_serial': '127.0.0.1:5555',
    'device.game_package': 'com.hypergryph.arknights'
  })
  expect(api.update_device_settings).not.toHaveBeenCalled()
  expect(component.candidateOptions.value).toEqual([
    { value: '127.0.0.1:5555', label: '127.0.0.1:5555 · device' }
  ])
  await component.save()
  expect(api.update_device_settings).toHaveBeenCalledExactlyOnceWith(
    0,
    component.changes.value,
    target,
    original
  )
})

it.each([
  ['device.installation_path', '/another/BlueStacks.app'],
  ['device.manager_path', '/another/manager'],
  ['device.config_path', '/another/config'],
  ['device.preset_id', 'manual.other'],
  ['device.instance_id', 'another'],
  ['device.instance_name', 'another']
])(
  'resubmits an explicitly selected Air address and clears it after editing %s',
  async (key, value) => {
    original.device.last_serial = '127.0.0.1:5555'
    await component.load()
    api.discover_device_settings.mockResolvedValue(airResult())
    await component.detect()
    component.selectCandidate('127.0.0.1:5555')
    expect(component.changes.value['device.last_serial']).toBe('127.0.0.1:5555')
    component.edit(key, value)
    expect(component.draft.value['device.last_serial']).toBe('')
    expect(component.confirmedSerial.value).toBeNull()
    await component.save()
    expect(api.update_device_settings.mock.calls[0][1]['device.last_serial']).toBe('')
  }
)

it('retains an explicitly reentered manual MuMu Pro address when switching the application path', async () => {
  original.device.preset_id = 'macos.mumu_pro'
  original.device.last_serial = '127.0.0.1:16384'
  await component.load()
  component.edit('device.installation_path', '/Applications/MuMuPlayer.app')
  component.edit('device.last_serial', '127.0.0.1:16384')
  await component.save()
  expect(api.update_device_settings.mock.calls[0][1]['device.last_serial']).toBe('127.0.0.1:16384')
})

it('keeps Air repair guidance and multiple ADB addresses available for an explicit choice', async () => {
  const result = airResult({
    ok: false,
    status: 'selection_required',
    serial: '',
    profile_patch: {},
    error: { code: 'multiple_devices', message: '请选择一个明确的设备 serial 后重试。' },
    candidates: [
      { serial: 'USB-other', state: 'offline' },
      { serial: '127.0.0.1:5555', state: 'device' }
    ]
  })
  api.discover_device_settings.mockResolvedValue(result)
  await component.detect()
  expect(component.candidateOptions.value).toEqual([
    { value: 'USB-other', label: 'USB-other · offline' },
    { value: '127.0.0.1:5555', label: '127.0.0.1:5555 · device' }
  ])
  expect(component.discovery.value.error).toEqual(result.error)
  expect(component.discovery.value.guidance).toBe(result.guidance)
  component.selectCandidate('not-in-the-result')
  expect(component.changes.value).toEqual({})
  component.selectCandidate('127.0.0.1:5555')
  expect(component.draft.value['device.last_serial']).toBe('127.0.0.1:5555')
  expect(component.draft.value['device.preset_id']).toBe('macos.bluestacks_air')
  expect(component.draft.value['device.installation_path']).toBe('')
  expect(api.update_device_settings).not.toHaveBeenCalled()
})

it('requires independent settings before selecting an Air ADB address outside the shared template', async () => {
  await loadPolicy()
  api.discover_device_settings.mockResolvedValue(airResult())
  await component.detect()
  component.selectCandidate('127.0.0.1:5555')
  expect(component.error.value).toContain('独立配置')
  expect(component.changes.value).toEqual({})
  await component.save()
  expect(api.update_device_settings).not.toHaveBeenCalled()

  component.setIndependent(true)
  await component.detect()
  component.selectCandidate('127.0.0.1:5555')
  expect(component.error.value).toBe('')
  expect(component.draft.value['device.last_serial']).toBe('127.0.0.1:5555')
  expect(component.draft.value['device.preset_id']).toBe('macos.bluestacks_air')
})

it('keeps instance discovery choices identified by their binding key', async () => {
  api.discover_device_settings.mockResolvedValue({
    kind: 'discovery',
    candidates: [
      {
        key: 'vm-2',
        preset_id: 'macos.mumu_pro',
        instance_name: 'Mower',
        instance_id: '2',
        binding: { preset_id: 'macos.mumu_pro', instance_id: '2', instance_name: 'Mower' }
      }
    ]
  })
  await component.detect()
  expect(component.candidateOptions.value).toEqual([
    { value: 'vm-2', label: 'MuMu Pro · Mower · 2' }
  ])
  component.selectCandidate('vm-2')
  expect(component.draft.value['device.instance_id']).toBe('2')
  expect(component.draft.value['device.last_serial']).toBe('')
})

it('cannot save defaults after a failed reload', async () => {
  api.get_device_settings.mockRejectedValue(new Error('unreadable'))
  await component.load()
  component.edit('performance_mode', 'low')
  await component.save()
  expect(component.disabled.value).toBe(true)
  expect(api.update_device_settings).not.toHaveBeenCalled()
})

it('discards a late discovery response after closing the editor', async () => {
  let finish
  api.discover_device_settings.mockImplementation(
    () =>
      new Promise((resolve) => {
        finish = resolve
      })
  )
  const pending = component.detect()
  await Promise.resolve()
  hooks.unmounted.forEach((callback) => callback())
  finish({ candidates: [{ key: 'stale' }] })
  await pending
  expect(component.discovery.value).toBeNull()
  expect(emit).not.toHaveBeenCalled()
})

it('clears the previous endpoint immediately when editing the target preset', async () => {
  component.edit('device.preset_id', 'macos.avd')
  expect(component.draft.value['device.last_serial']).toBe('')
  await component.save()
  expect(api.update_device_settings).toHaveBeenCalledWith(
    0,
    {
      'device.preset_id': 'macos.avd',
      'device.instance_name': '',
      'device.last_serial': '',
      'device.instance_uuid': '',
      'device.topology_fingerprint': ''
    },
    target,
    original
  )
})

async function loadPolicy(independent = false) {
  const legacy = await api.get_device_settings()
  const sharedKeys = [
    'device.preset_id',
    'device.installation_path',
    'device.manager_path',
    'device.config_path',
    'device.screenshot_backend',
    'device.touch_backend',
    'custom_screenshot.command',
    'performance_mode',
    'waiting_scene'
  ]
  const originalPolicy = {
    revision: 'captured-policy',
    shared_values: Object.fromEntries(
      sharedKeys.map((key) => [
        key,
        key.split('.').reduce((value, part) => value?.[part], original)
      ])
    )
  }
  api.get_device_settings.mockResolvedValue({
    ...legacy,
    independent_configuration: independent,
    shared_keys: sharedKeys,
    original_policy: originalPolicy
  })
  await component.load()
  return originalPolicy
}

it('keeps the server editable beside a shared preset without duplicating it in advanced fields', async () => {
  await loadPolicy()
  expect(component.profileFields.value).toEqual([])
  expect(component.packageOptions.value.map(({ label }) => label)).toEqual(['官服', 'Bilibili 服'])
  component.editProfile('game_package', 'com.hypergryph.arknights.bilibili')
  expect(component.changes.value).toEqual({
    'device.game_package': 'com.hypergryph.arknights.bilibili'
  })
  component.advanced.value = true
  expect(component.profileFields.value.some(({ key }) => key === 'game_package')).toBe(false)
  expect(component.additionalFields.value.some(({ key }) => key === 'device.game_package')).toBe(
    false
  )
  expect(component.profileFields.value.find(({ key }) => key === 'preset_id').disabled).toBe(true)
})

it('shows both detected servers in a single selector without changing the draft', async () => {
  await loadPolicy()
  api.test_device_settings = vi.fn(async () => ({
    ok: false,
    packages: ['com.hypergryph.arknights.bilibili', 'com.hypergryph.arknights'],
    error: { fields: ['game_package'] }
  }))
  await component.testConnection()
  expect(component.packageOptions.value).toEqual([
    { value: 'com.hypergryph.arknights.bilibili', label: 'Bilibili 服' },
    { value: 'com.hypergryph.arknights', label: '官服' }
  ])
  expect(component.profileFields.value).toEqual([])
  expect(component.hasChanges.value).toBe(false)
})

it('labels whole groups only when all fields use the same source', async () => {
  await loadPolicy()
  const performance = () => component.groups.value.find(({ name }) => name === '性能')
  expect(performance()).toBeUndefined()
  component.advanced.value = true
  expect(performance().source).toBe('来自通用设置')
  component.fields.value.push({ key: 'screenshot_interval', group: '性能', kind: 'integer' })
  component.overrideKeys.value = ['screenshot_interval']
  expect(performance().source).toBe('')
  component.requestIndependent(true)
  expect(component.fieldSource('performance_mode')).toBe('本实例值')
  expect(component.fieldSource('screenshot_interval')).toBe('来自通用设置')
  component.advanced.value = false
  expect(component.profileFields.value.map(({ key }) => key)).toEqual(['preset_id'])
})

it('shows inherited connection values but rejects editing them', async () => {
  await loadPolicy()
  expect(component.visibleFields.value.map(({ key }) => key)).toContain('device.screenshot_backend')
  expect(
    component.backendFields.value.find(({ key }) => key === 'screenshot_backend')
  ).toMatchObject({
    value: 'droidcast',
    source: '来自通用设置',
    disabled: true
  })
  component.edit('custom_screenshot.command', 'hidden-command')
  component.edit('device.screenshot_backend', 'mumu_ipc')
  component.edit('device.preset_id', 'macos.avd')
  component.edit('device.installation_path', '/hidden')
  component.edit('device.last_serial', 'hidden:5555')
  component.edit('waiting_scene', { ...original.waiting_scene, LOADING: [7, 30] })
  expect(component.changes.value).toEqual({})
  expect(component.hasChanges.value).toBe(false)
  await component.save()
  expect(api.update_device_settings).not.toHaveBeenCalled()
})

it('retains the complete editable form and four-argument discovery for a legacy API', async () => {
  expect(component.visibleFields.value.map(({ key }) => key)).toContain('device.preset_id')
  expect(component.visibleFields.value.map(({ key }) => key)).toContain('device.last_serial')
  expect(component.visibleFields.value.map(({ key }) => key)).toContain('device.screenshot_backend')
  expect(component.visibleFields.value.map(({ key }) => key)).not.toContain('device.instance_uuid')
  await component.detect()
  expect(api.discover_device_settings).toHaveBeenCalledExactlyOnceWith(0, {}, target, original)
})

it('never opens the path picker for a fixed shared template field', async () => {
  await loadPolicy()
  await component.browse({ key: 'device.installation_path', kind: 'directory' })
  expect(api.select_device_path).not.toHaveBeenCalled()
})

it('saves the three manual instance choices with safe identity clearing and no fixed fields', async () => {
  await loadPolicy()
  component.edit('device.instance_id', '2')
  component.edit('device.instance_name', 'second')
  component.edit('device.game_package', 'com.hypergryph.arknights.bilibili')
  await component.save()
  expect(api.update_device_settings.mock.calls[0][1]).toEqual({
    'device.instance_id': '2',
    'device.instance_name': 'second',
    'device.game_package': 'com.hypergryph.arknights.bilibili',
    'device.instance_uuid': '',
    'device.topology_fingerprint': ''
  })
})

it('selects a matching detected instance without submitting its template or ADB address', async () => {
  const originalPolicy = await loadPolicy()
  api.discover_device_settings.mockResolvedValue({
    candidates: [
      {
        key: 'selected',
        binding: {
          preset_id: 'manual.other',
          installation_path: '/saved',
          manager_path: '/saved/tool',
          config_path: '',
          instance_id: '1',
          instance_name: 'second',
          instance_uuid: 'detected-uuid',
          topology_fingerprint: 'detected-fingerprint',
          last_serial: 'unverified:5555'
        }
      }
    ]
  })
  await component.detect()
  expect(api.discover_device_settings).toHaveBeenCalledExactlyOnceWith(0, {}, target, original, {
    independent_configuration: false,
    original_policy: originalPolicy
  })
  component.selectCandidate('selected')
  expect(component.changes.value).toEqual({
    'device.instance_id': '1',
    'device.instance_name': 'second',
    'device.instance_uuid': 'detected-uuid',
    'device.topology_fingerprint': 'detected-fingerprint'
  })
  await component.save()
  expect(api.update_device_settings).toHaveBeenCalledExactlyOnceWith(
    0,
    component.changes.value,
    target,
    original,
    { independent_configuration: false, original_policy: originalPolicy }
  )
})

it.each([
  ['preset_id', 'macos.avd'],
  ['installation_path', '/another'],
  ['manager_path', '/another/tool'],
  ['config_path', '/another.conf']
])('rejects a detected instance with a different shared %s', async (field, value) => {
  await loadPolicy()
  api.discover_device_settings.mockResolvedValue({
    candidates: [
      { key: 'different', binding: { [field]: value, instance_id: '1', instance_uuid: 'other' } }
    ]
  })
  await component.detect()
  component.selectCandidate('different')
  expect(component.changes.value).toEqual({})
  expect(component.error.value).toContain('与通用设置不同')
  expect(component.error.value).toContain('独立配置')
})

it('checks the detected preset even when it is only reported on the candidate', async () => {
  await loadPolicy()
  api.discover_device_settings.mockResolvedValue({
    candidates: [{ key: 'different', preset_id: 'macos.avd', binding: { instance_id: '1' } }]
  })
  await component.detect()
  component.selectCandidate('different')
  expect(component.changes.value).toEqual({})
  expect(component.error.value).toContain('与通用设置不同')
})

it('rejects a candidate the backend identified as outside the shared template', async () => {
  await loadPolicy()
  api.discover_device_settings.mockResolvedValue({
    candidates: [
      { key: 'different', shared_template_matches: false, binding: { instance_id: '1' } }
    ]
  })
  await component.detect()
  component.selectCandidate('different')
  expect(component.changes.value).toEqual({})
  expect(component.error.value).toContain('与通用设置不同')
})

it('accepts the backend projection of a same-template candidate with an automatically resolved path', async () => {
  original.device.manager_path = ''
  await loadPolicy()
  api.discover_device_settings.mockResolvedValue({
    candidates: [
      {
        key: 'projected',
        shared_template_matches: true,
        binding: {
          preset_id: 'manual.other',
          installation_path: '/saved',
          manager_path: '',
          config_path: '',
          instance_id: '1',
          instance_name: 'second'
        }
      }
    ]
  })
  await component.detect()
  component.selectCandidate('projected')
  expect(component.error.value).toBe('')
  expect(component.draft.value['device.manager_path']).toBe('')
  expect(component.changes.value).toEqual({
    'device.instance_id': '1',
    'device.instance_name': 'second',
    'device.instance_uuid': '',
    'device.topology_fingerprint': ''
  })
})

it('clears previous derived identity when a detected candidate supplies no identity metadata', async () => {
  await loadPolicy()
  api.discover_device_settings.mockResolvedValue({
    candidates: [{ key: 'selected', binding: { instance_id: '1', instance_name: 'second' } }]
  })
  await component.detect()
  component.selectCandidate('selected')
  expect(component.changes.value).toEqual({
    'device.instance_id': '1',
    'device.instance_name': 'second',
    'device.instance_uuid': '',
    'device.topology_fingerprint': ''
  })
})

it('enables independent configuration from inherited values without requiring a field edit', async () => {
  const originalPolicy = await loadPolicy()
  component.setIndependent(true)
  expect(component.draft.value.performance_mode).toBe('high')
  expect(component.visibleFields.value.some(({ key }) => key === 'custom_screenshot.command')).toBe(
    false
  )
  expect(component.visibleFields.value.map(({ key }) => key)).toContain('device.screenshot_backend')
  expect(component.hasChanges.value).toBe(true)
  await component.save()
  expect(api.update_device_settings).toHaveBeenCalledExactlyOnceWith(0, {}, target, original, {
    independent_configuration: true,
    original_policy: originalPolicy
  })
  expect(emit).toHaveBeenCalledWith('saved')
})

it('uses the captured shared template when disabling a different independent template', async () => {
  await loadPolicy(true)
  component.originalPolicy.value.shared_values['device.preset_id'] = 'macos.avd'
  component.originalPolicy.value.shared_values['device.installation_path'] = '/shared-sdk'
  component.setIndependent(false)
  expect(component.draft.value['device.preset_id']).toBe('macos.avd')
  expect(component.draft.value['device.installation_path']).toBe('/shared-sdk')
  expect(component.changes.value).toEqual({
    'device.instance_uuid': '',
    'device.topology_fingerprint': ''
  })
  await component.detect()
  expect(api.discover_device_settings).toHaveBeenCalledExactlyOnceWith(
    0,
    component.changes.value,
    target,
    original,
    { independent_configuration: false, original_policy: component.originalPolicy.value }
  )
})

it('discards fixed parameter edits when returning to shared configuration and keeps only the instance choice', async () => {
  const originalPolicy = await loadPolicy(true)
  component.edit('performance_mode', 'low')
  component.edit('custom_screenshot.command', 'new-command')
  component.edit('device.preset_id', 'macos.avd')
  component.edit('device.instance_id', '2')
  component.edit('device.instance_name', 'second')
  component.edit('device.last_serial', 'local:5555')
  component.setIndependent(false)
  expect(component.draft.value.performance_mode).toBe('high')
  expect(component.draft.value['custom_screenshot.command']).toBe('saved-command')
  expect(component.draft.value['device.preset_id']).toBe('manual.other')
  expect(component.draft.value['device.last_serial']).toBe('')
  await component.save()
  expect(api.update_device_settings).toHaveBeenCalledExactlyOnceWith(
    0,
    {
      'device.instance_id': '2',
      'device.instance_name': 'second',
      'device.instance_uuid': '',
      'device.topology_fingerprint': ''
    },
    target,
    original,
    { independent_configuration: false, original_policy: originalPolicy }
  )
})

it('retains independent edits when the policy snapshot is rejected by the backend', async () => {
  await loadPolicy()
  component.setIndependent(true)
  component.edit('performance_mode', 'low')
  api.update_device_settings.mockRejectedValue(new Error('通用设置已变化，请重新加载'))
  await component.save()
  expect(component.independentConfiguration.value).toBe(true)
  expect(component.changes.value).toEqual({ performance_mode: 'low' })
  expect(component.error.value).toContain('重新加载')
  expect(emit).not.toHaveBeenCalled()
})

it('saves independent scene waits without mutating the original or inherited snapshot', async () => {
  const originalPolicy = await loadPolicy()
  component.setIndependent(true)
  expect(component.visibleFields.value.some(({ key }) => key === 'waiting_scene')).toBe(true)
  const changed = { ...original.waiting_scene, LOADING: [5, 30] }
  component.edit('waiting_scene', changed)
  expect(component.initial.value.waiting_scene.LOADING).toEqual([2, 30])
  expect(original.waiting_scene.LOADING).toEqual([2, 30])
  expect(originalPolicy.shared_values.waiting_scene.LOADING).toEqual([2, 30])
  expect(component.changes.value).toEqual({ waiting_scene: changed })
  await component.save()
  expect(api.update_device_settings).toHaveBeenCalledExactlyOnceWith(
    0,
    { waiting_scene: changed },
    target,
    original,
    { independent_configuration: true, original_policy: originalPolicy }
  )
})

it('compares waiting values structurally and resets independent table drafts on returning to shared mode', async () => {
  const originalPolicy = await loadPolicy(true)
  component.edit('waiting_scene', structuredClone(original.waiting_scene))
  expect(component.hasChanges.value).toBe(false)
  component.edit('waiting_scene', { ...original.waiting_scene, LOADING: [7, 30] })
  component.setIndependent(false)
  expect(component.draft.value.waiting_scene).toEqual(originalPolicy.shared_values.waiting_scene)
  expect(component.changes.value).toEqual({})
  component.setIndependent(true)
  component.draft.value.waiting_scene.LOADING[0] = 9
  expect(originalPolicy.shared_values.waiting_scene.LOADING).toEqual([2, 30])
  expect(component.initial.value.waiting_scene.LOADING).toEqual([2, 30])
  expect(original.waiting_scene.LOADING).toEqual([2, 30])
})

it('fails closed on a response with incomplete connection inheritance metadata', async () => {
  const legacy = await api.get_device_settings()
  api.get_device_settings.mockResolvedValue({ ...legacy, independent_configuration: false })
  await component.load()
  expect(component.disabled.value).toBe(true)
  expect(component.original.value).toBeNull()
  expect(component.error.value).toContain('继承信息不完整')
  component.setIndependent(true)
  await component.save()
  expect(api.update_device_settings).not.toHaveBeenCalled()
})

async function loadOverrides() {
  const originalPolicy = await loadPolicy()
  const result = await api.get_device_settings()
  originalPolicy.shared_values = {
    ...originalPolicy.shared_values,
    maa_path: '/common/maa',
    screenshot: 2,
    screenshot_archive_limit_mb: 900,
    startup_mode: 'window'
  }
  originalPolicy.local_values = {
    maa_path: '/saved/maa',
    screenshot: 7,
    screenshot_archive_limit_mb: 123
  }
  const instanceOverride = { local_keys: [], manager_values: {} }
  api.get_device_settings.mockResolvedValue({
    ...result,
    values: {
      ...result.values,
      maa_path: '/common/maa',
      screenshot: 2,
      screenshot_archive_limit_mb: 900,
      startup_mode: 'window'
    },
    fields: [
      ...result.fields,
      { key: 'maa_path', label: 'MAA 安装目录', group: '程序位置', kind: 'directory' },
      { key: 'screenshot', label: '截图保存时间（小时）', group: '截图保存', kind: 'number' },
      {
        key: 'screenshot_archive_limit_mb',
        label: '报错归档空间上限（MiB）',
        group: '截图保存',
        kind: 'number'
      },
      { key: 'startup_mode', label: '启动方式', group: '实例启动', kind: 'select' }
    ],
    original_policy: originalPolicy,
    instance_override: instanceOverride,
    override_keys: ['maa_path', 'screenshot', 'screenshot_archive_limit_mb', 'startup_mode']
  })
  await component.load()
  return originalPolicy
}

it.each([
  ['maa_path', '/common/maa', '/saved/maa'],
  ['screenshot', 2, 7],
  ['screenshot_archive_limit_mb', 900, 123]
])(
  'saves %s as a local value even when it equals the opening common value',
  async (key, common, local) => {
    const originalPolicy = await loadOverrides()
    component.setLocalValue(key, true)
    expect(component.draft.value[key]).toBe(local)
    component.edit(key, common)
    component.edit('performance_mode', 'low')
    component.edit('device.installation_path', '/other-template')
    await component.save()
    expect(api.update_device_settings).toHaveBeenCalledExactlyOnceWith(
      0,
      { [key]: common },
      target,
      component.original.value,
      {
        independent_configuration: false,
        original_policy: originalPolicy,
        instance_override: { local_keys: [key], manager_values: {} }
      }
    )
    expect(component.initial.value[key]).toBe(common)
    expect(originalPolicy.local_values[key]).toBe(local)
    expect(emit).toHaveBeenCalledWith('saved')
  }
)

it.each([
  ['startup_mode', 'background', 'window'],
  ['instance_page_mode', 'webview', 'browser']
])(
  'shows the default %s after removing a local mode without a selected common value',
  async (key, local, defaultValue) => {
    const originalPolicy = await loadOverrides()
    const result = await api.get_device_settings()
    delete originalPolicy.shared_values[key]
    const instanceOverride = { local_keys: [], manager_values: { [key]: local } }
    originalPolicy.instance_override = structuredClone(instanceOverride)
    api.get_device_settings.mockResolvedValue({
      ...result,
      values: { ...result.values, [key]: local },
      fields: [
        ...result.fields.filter((field) => field.key !== key),
        { key, group: '实例启动', kind: 'select', default: defaultValue }
      ],
      instance_override: instanceOverride,
      override_keys: [...new Set([...result.override_keys, key])]
    })
    await component.load()
    component.setLocalValue(key, false)
    expect(component.draft.value[key]).toBe(defaultValue)
    await component.save()
    expect(api.update_device_settings).toHaveBeenCalledExactlyOnceWith(
      0,
      {},
      target,
      component.original.value,
      {
        independent_configuration: false,
        original_policy: originalPolicy,
        instance_override: { local_keys: [], manager_values: {} }
      }
    )
  }
)

it('offers local common-field overrides while retaining shared device connections', async () => {
  const originalPolicy = await loadOverrides()
  expect(component.visibleFields.value.some(({ key }) => key === 'maa_path')).toBe(true)
  component.edit('maa_path', '/forged')
  expect(component.changes.value).toEqual({})
  component.setLocalValue('maa_path', true)
  expect(component.draft.value.maa_path).toBe('/saved/maa')
  component.edit('maa_path', '/instance/maa')
  component.setLocalValue('screenshot', true)
  component.edit('screenshot', 9)
  component.setLocalValue('startup_mode', true)
  component.edit('startup_mode', 'background')
  await component.save()
  expect(api.update_device_settings).toHaveBeenCalledExactlyOnceWith(
    0,
    { maa_path: '/instance/maa', screenshot: 9, startup_mode: 'background' },
    target,
    component.original.value,
    {
      independent_configuration: false,
      original_policy: originalPolicy,
      instance_override: {
        local_keys: ['maa_path', 'screenshot'],
        manager_values: { startup_mode: 'background' }
      }
    }
  )
})

it('returning one item to common settings drops its unsaved edit and preserves other local choices', async () => {
  await loadOverrides()
  component.setLocalValue('maa_path', true)
  component.edit('maa_path', '/unsaved')
  component.setLocalValue('screenshot', true)
  component.edit('screenshot', 9)
  component.setLocalValue('maa_path', false)
  expect(component.draft.value.maa_path).toBe('/common/maa')
  expect(component.changes.value).toEqual({ screenshot: 9 })
  expect(component.instanceOverride.value.local_keys).toEqual(['screenshot'])
  component.setIndependent(true)
  component.setIndependent(false)
  expect(component.draft.value.screenshot).toBe(9)
})

it('saves one idle action from the instance editor and retains hidden connection values', async () => {
  const result = await api.get_device_settings()
  api.get_device_settings.mockResolvedValue({
    ...result,
    values: {
      ...original,
      close_simulator_when_idle: true,
      exit_game_when_idle: true,
      return_home_when_idle: true
    },
    fields: [
      ...result.fields,
      ...['close_simulator_when_idle', 'exit_game_when_idle', 'return_home_when_idle'].map(
        (key) => ({ key, group: '游戏启动与空闲', kind: 'boolean' })
      )
    ]
  })
  await component.load()
  const idle = () =>
    component.visibleFields.value.filter(({ key }) =>
      ['close_simulator_when_idle', 'exit_game_when_idle', 'return_home_when_idle'].includes(key)
    )
  expect(idle()).toHaveLength(1)
  expect(idle()[0].kind).toBe('idle_action')
  expect(component.idleAction(component.draft.value)).toBe('close')
  expect(component.hasChanges.value).toBe(false)
  component.editIdleAction('home')
  await component.save()
  expect(api.update_device_settings.mock.calls[0][1]).toEqual({
    close_simulator_when_idle: false,
    exit_game_when_idle: false
  })
  expect(component.draft.value.return_home_when_idle).toBe(true)
  expect(component.draft.value['custom_screenshot.command']).toBe('saved-command')
  expect(component.visibleFields.value.some(({ key }) => key === 'custom_screenshot.command')).toBe(
    false
  )
  component.edit('device.screenshot_backend', 'custom')
  expect(component.visibleFields.value.some(({ key }) => key === 'custom_screenshot.command')).toBe(
    true
  )
  expect(component.draft.value['custom_screenshot.command']).toBe('saved-command')
})

it('keeps idle choices locked while using shared connection settings', async () => {
  await loadPolicy()
  const keys = ['close_simulator_when_idle', 'exit_game_when_idle', 'return_home_when_idle']
  component.fields.value.push(
    ...keys.map((key) => ({ key, group: '游戏启动与空闲', kind: 'boolean' }))
  )
  component.editIdleAction('close')
  expect(component.changes.value).toEqual({})
  expect(component.visibleFields.value.some(({ key }) => keys.includes(key))).toBe(true)
  expect(component.editableField('close_simulator_when_idle')).toBe(false)
})

it('tests the draft through the manager bridge without saving or replacing the target', async () => {
  component.edit('device.last_serial', 'chosen:5555')
  const result = { ok: true, status: 'ready', serial: 'chosen:5555' }
  api.test_device_settings = vi.fn(async () => result)
  const testing = component.testConnection()
  expect(component.connectionStatus.value).toBe('正在测试连接')
  await testing
  expect(api.test_device_settings).toHaveBeenCalledExactlyOnceWith(
    0,
    { 'device.last_serial': 'chosen:5555' },
    target,
    original
  )
  expect(component.testResult.value).toEqual(result)
  expect(component.deviceState.value.statusDisplayLabel).toBe('连接正常')
  expect(api.update_device_settings).not.toHaveBeenCalled()
  component.edit('device.instance_id', '2')
  expect(component.testResult.value).toBeNull()
  expect(component.draft.value['device.last_serial']).toBe('')
})

it('retains the draft on failed testing and reveals the native repair field', async () => {
  api.test_device_settings = vi.fn(async () => ({
    ok: false,
    error: {
      code: 'missing_adb',
      message: '没有可用的 ADB',
      fields: ['adb_path']
    }
  }))
  await component.testConnection()
  expect(component.testResult.value.error.message).toBe('没有可用的 ADB')
  expect(component.profileFields.value.some(({ key }) => key === 'adb_path')).toBe(true)
  expect(component.changes.value).toEqual({})
  expect(api.update_device_settings).not.toHaveBeenCalled()
})

it('asks before discarding independent connection edits and leaves the draft intact until confirmed', async () => {
  await loadPolicy(true)
  component.edit('performance_mode', 'low')
  component.requestIndependent(false)
  expect(component.confirmShared.value).toBe(true)
  expect(component.independentConfiguration.value).toBe(true)
  expect(component.draft.value.performance_mode).toBe('low')
  component.confirmIndependentChange()
  expect(component.independentConfiguration.value).toBe(false)
  expect(component.draft.value.performance_mode).toBe('high')
})

it.each([0, 2])('locks MAA to the bridge while MuMu app %i is selected', async (index) => {
  Object.assign(original.device, {
    preset_id: 'windows.mumu12',
    screenshot_backend: 'mumu_ipc',
    touch_backend: 'mumu_ipc'
  })
  Object.assign(original, { maa_conn_preset: 'General', maa_touch_option: 'maatouch' })
  const legacy = await api.get_device_settings()
  legacy.fields.push(
    { key: 'maa_conn_preset', group: '截图与触控', kind: 'text' },
    { key: 'maa_touch_option', group: '截图与触控', kind: 'select' }
  )
  api.get_device_settings.mockResolvedValue(legacy)
  await loadPolicy(true)
  const maaFields = () =>
    component.visibleFields.value.map(({ key }) => key).filter((key) => key.startsWith('maa_'))
  expect(maaFields()).toEqual(['maa_conn_preset', 'maa_touch_option'])
  component.editProfile('mumu_app_index', index)
  expect(maaFields()).toEqual([])
  component.edit('maa_conn_preset', 'MuMuEmulator12')
  component.edit('maa_touch_option', 'minitouch')
  expect(component.changes.value).toEqual({ 'device.mumu_app_index': index })
  component.editProfile('mumu_app_index', null)
  expect(maaFields()).toEqual(['maa_conn_preset', 'maa_touch_option'])
  expect(component.draft.value.maa_conn_preset).toBe('General')
  expect(component.draft.value.maa_touch_option).toBe('maatouch')
  component.edit('maa_conn_preset', 'MowerBridge')
  expect(maaFields()).toEqual(['maa_conn_preset'])
  component.edit('maa_conn_preset', 'CustomPreset')
  expect(maaFields()).toEqual(['maa_conn_preset', 'maa_touch_option'])
  expect(component.draft.value.maa_touch_option).toBe('maatouch')
})

it.each([true, false])('binds one MuMu app with independent settings %s', async (independent) => {
  Object.assign(original.device, {
    preset_id: 'windows.mumu12',
    screenshot_backend: 'mumu_ipc',
    touch_backend: 'mumu_ipc'
  })
  await loadPolicy(independent)
  expect(component.showMumuApp.value).toBe(true)
  expect(
    component.additionalFields.value.some((field) => field.key === 'device.mumu_app_index')
  ).toBe(false)
  component.editProfile('mumu_app_index', 2)
  expect(component.changes.value).toEqual({ 'device.mumu_app_index': 2 })
  expect(component.backendFields.value.every((field) => field.disabled)).toBe(true)
  component.editProfile('mumu_app_index', 0)
  expect(component.appSelected.value).toBe(true)
  api.test_device_settings = vi.fn(async () => ({ ok: true }))
  await component.testConnection()
  expect(api.test_device_settings.mock.calls[0][1]).toEqual({ 'device.mumu_app_index': 0 })
  await component.save()
  expect(api.update_device_settings.mock.calls[0][1]).toEqual({ 'device.mumu_app_index': 0 })
})

it('clears a saved app when disabled or another MuMu instance is chosen', async () => {
  expect(component.showMumuApp.value).toBe(false)
  Object.assign(original.device, {
    preset_id: 'windows.mumu12',
    screenshot_backend: 'mumu_ipc',
    touch_backend: 'mumu_ipc',
    mumu_app_index: 3
  })
  await loadPolicy()
  component.editProfile('mumu_app_index', null)
  expect(component.changes.value).toEqual({ 'device.mumu_app_index': null })
  component.editProfile('mumu_app_index', 1)
  component.discovery.value = { candidates: [{ key: 'other', binding: { instance_id: '2' } }] }
  component.selectCandidate('other')
  expect(component.changes.value['device.mumu_app_index']).toBeNull()
})

it('shows the current shared backends as soon as the app binding is cleared', async () => {
  Object.assign(original.device, {
    preset_id: 'windows.mumu12',
    mumu_app_index: 2,
    screenshot_backend: 'mumu_ipc',
    touch_backend: 'mumu_ipc'
  })
  const policy = await loadPolicy()
  policy.shared_values['device.screenshot_backend'] = 'droidcast'
  policy.shared_values['device.touch_backend'] = 'scrcpy'
  component.editProfile('mumu_app_index', null)
  expect(component.profile.value).toMatchObject({
    screenshot_backend: 'droidcast',
    touch_backend: 'scrcpy'
  })
  expect(component.changes.value).toEqual({ 'device.mumu_app_index': null })
})

it('requires a successful preflight for the current app binding before saving', async () => {
  Object.assign(original.device, {
    preset_id: 'windows.mumu12',
    screenshot_backend: 'mumu_ipc',
    touch_backend: 'mumu_ipc',
    mumu_app_index: 1
  })
  await loadPolicy()
  component.editProfile('mumu_app_index', 2)
  await component.save()
  expect(component.error.value).toContain('测试')
  api.test_device_settings = vi
    .fn()
    .mockResolvedValueOnce({ ok: false })
    .mockResolvedValue({ ok: true })
  await component.testConnection()
  await component.save()
  expect(api.update_device_settings).not.toHaveBeenCalled()
  await component.testConnection()
  expect(component.appTestRequired.value).toBe(false)
  component.editProfile('mumu_app_index', 0)
  await component.save()
  expect(api.update_device_settings).not.toHaveBeenCalled()
  await component.testConnection()
  component.editProfile('game_package', 'com.hypergryph.arknights.bilibili')
  await component.save()
  expect(api.update_device_settings).not.toHaveBeenCalled()
  component.editProfile('mumu_app_index', null)
  await component.save()
  expect(api.update_device_settings).toHaveBeenCalledOnce()
})

it('submits a reselected app number explicitly after changing the emulator instance', async () => {
  Object.assign(original.device, {
    preset_id: 'windows.mumu12',
    screenshot_backend: 'mumu_ipc',
    touch_backend: 'mumu_ipc',
    mumu_app_index: 1
  })
  await loadPolicy()
  component.editProfile('instance_id', '2')
  component.editProfile('mumu_app_index', 1)
  expect(component.appTestRequired.value).toBe(true)
  api.test_device_settings = vi.fn(async () => ({ ok: true }))
  await component.testConnection()
  await component.save()
  const tested = api.test_device_settings.mock.calls[0][1]
  expect(tested).toMatchObject({ 'device.instance_id': '2', 'device.mumu_app_index': 1 })
  expect(api.update_device_settings.mock.calls[0][1]).toEqual(tested)
})
