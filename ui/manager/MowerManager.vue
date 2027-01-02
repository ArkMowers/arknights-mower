<script setup>
import { tipProps } from '@/utils/hoverTips'
import SearchIcon from '@vicons/ionicons5/es/SearchOutline'
import MoreIcon from '@vicons/ionicons5/es/EllipsisHorizontal'
import PlusIcon from '@vicons/ionicons5/es/Add'
import PlayIcon from '@vicons/ionicons5/es/Play'
import StopIcon from '@vicons/ionicons5/es/Stop'
import WarningIcon from '@vicons/ionicons5/es/WarningOutline'
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { initializeManager, managerCall } from './bridge.js'

import CommonSettings from './CommonSettings.vue'
import MumuAdSettings from '@/components/MumuAdSettings.vue'
import ManagerNavigation from './ManagerNavigation.vue'
import SettingsGroup from '@/configuration/kit/SettingsGroup.vue'
import SettingsRow from '@/configuration/kit/SettingsRow.vue'
import ManagerTools from './ManagerTools.vue'
import DeviceSettingsEditor from './DeviceSettingsEditor.vue'

const toolsOpen = ref(false)
const toolsLoaded = ref(false)
const tools = ref(null)
const settingsPage = ref('common')
const pendingPage = ref(null)
const content = ref(null)
const deviceEditor = ref(null)
const preview = ref(null)
const previewLoading = ref(false)
const previewRevision = ref(0)
const instances = ref([])
const search = ref('')
const stateFilter = ref('all')
const selectedKeys = ref([])
const selectedConfirmation = ref(null)
const displayedSelection = ref(null)
watch(
  selectedConfirmation,
  (value) => {
    if (value) displayedSelection.value = value
  },
  { flush: 'sync' }
)
const selectedResult = ref(null)
const instanceKey = (instance) => JSON.stringify([instance.name, instance.path])
const needsAttention = (instance) =>
  instance.state === 'stopped' && Boolean(instance.reason || !instance.path)
const visibleInstances = computed(() => {
  const query = search.value.trim().toLowerCase()
  return instances.value
    .map((instance, idx) => ({ instance, idx }))
    .filter(
      ({ instance }) =>
        (!query ||
          [instance.name, instance.path, instance.port || '随机']
            .join(' ')
            .toLowerCase()
            .includes(query)) &&
        (stateFilter.value === 'all' ||
          (stateFilter.value === 'attention'
            ? needsAttention(instance)
            : instance.state === stateFilter.value))
    )
})
const selectedInstances = computed(() =>
  instances.value.flatMap((instance, idx) =>
    selectedKeys.value.includes(instanceKey(instance)) ? [{ ...instance, idx }] : []
  )
)
const visibleSelectedCount = computed(
  () =>
    visibleInstances.value.filter(({ instance }) =>
      selectedKeys.value.includes(instanceKey(instance))
    ).length
)
const allVisibleSelected = computed(
  () =>
    visibleInstances.value.length > 0 &&
    visibleSelectedCount.value === visibleInstances.value.length
)
const selectionSummary = computed(() => {
  const results = selectedResult.value?.results || []
  return `已派发 ${results.filter((row) => row.status === 'dispatched').length} 项，跳过 ${results.filter((row) => row.status === 'skipped').length} 项，失败 ${results.filter((row) => row.status === 'failed').length} 项`
})
function clearFilters() {
  search.value = ''
  stateFilter.value = 'all'
}
function selectInstance(instance, selected) {
  if (unavailable.value) return
  const key = instanceKey(instance)
  selectedKeys.value = selected
    ? [...new Set([...selectedKeys.value, key])]
    : selectedKeys.value.filter((item) => item !== key)
}
function selectVisible(selected) {
  if (unavailable.value) return
  const keys = visibleInstances.value.map(({ instance }) => instanceKey(instance))
  selectedKeys.value = selected
    ? [...new Set([...selectedKeys.value, ...keys])]
    : selectedKeys.value.filter((key) => !keys.includes(key))
}
function confirmSelected(action) {
  if (
    unavailable.value ||
    !['start', 'stop'].includes(action) ||
    !selectedInstances.value.length ||
    typeof api()?.control_instances !== 'function'
  )
    return
  selectedConfirmation.value = {
    action,
    targets: selectedInstances.value.map(({ idx, name, path }) => ({ idx, name, path }))
  }
}
async function applySelected() {
  const request = selectedConfirmation.value
  if (!request || unavailable.value) return
  selectedConfirmation.value = null
  selectedResult.value = null
  await execute(async () => {
    const result = await api().control_instances(request.action, request.targets)
    if (!Array.isArray(result?.results)) throw new Error(result?.message || '无法读取批量操作结果')
    selectedResult.value = result
    return { ok: true }
  })
}
function instanceMenu(instance) {
  const locked = unavailable.value || !instance.editable
  return [
    { label: '实例配置', key: 'settings', disabled: locked || !instance.path },
    { label: '重命名', key: 'name', disabled: locked },
    { label: '选择保存目录', key: 'path', disabled: locked },
    {
      label: '打开内置窗口',
      key: 'window',
      disabled: unavailable.value || !instance.can_open_browser
    },
    { type: 'divider', key: 'divider' },
    { label: '移除实例', key: 'remove', disabled: locked }
  ]
}
function handleInstanceMenu(key, idx) {
  if (key === 'path') return selectPath(idx)
  if (key === 'remove') return confirmDelete(idx)
  if (key === 'window')
    return execute(() =>
      api().start(idx, { name: instances.value[idx].name, path: instances.value[idx].path })
    )
  if (['settings', 'name'].includes(key)) edit(idx, key)
}
function handleGlobalAction(key) {
  if (key === 'pages') return openAllInstancePages()
  if (['start', 'stop'].includes(key)) confirmBulk(key)
}
const loading = ref(true)
const ready = ref(false)
const connected = ref(false)
const busy = ref(false)
const error = ref('')
const savedNotice = ref('')
const initializationError = ref('')
const confirmation = ref(null)
const pageOpening = ref(null)
const pageMode = ref('browser')
const rememberPageMode = ref(false)
const pageResult = ref(null)
const pageSummary = computed(() => {
  const count = (status) => (pageResult.value || []).filter((item) => item.status === status).length
  return `已派发 ${count('opened')} 个页面，跳过 ${count('skipped')} 个，失败 ${count('failed')} 个`
})
const deleting = ref(null)
const editing = ref(null)
const displayedEditing = ref(null)
// Keep the closing dialog's content and dimensions until its leave transition finishes.
watch(
  editing,
  (editor) => {
    if (editor) displayedEditing.value = editor
    else if (displayedEditing.value?.kind === 'batch') {
      displayedEditing.value = null
      batchDraft.value = []
      pendingPage.value = null
    }
  },
  { flush: 'sync' }
)
const draft = ref({ name: '', token: '', port: null })
const batchDraft = ref([])
const batchAiRead = ref(false)
const batchBooleanColumns = [
  { key: 'ai_assistant_enabled', label: 'Mower AI 助手', change: changeBatchAssistant },
  { key: 'start_automatically', label: '启动后自动开始', change: changeBatchAutomatic },
  { key: 'extra_settings_visible', label: '更新与维护', change: changeBatchExtraSettings }
]
const batchSelection = computed(() => {
  const editableRows = batchDraft.value.filter((_, idx) => batchEditable(idx))
  return Object.fromEntries(
    batchBooleanColumns.map(({ key }) => {
      const selected = editableRows.filter((row) => row[key]).length
      return [
        key,
        {
          checked: editableRows.length > 0 && selected === editableRows.length,
          indeterminate: selected > 0 && selected < editableRows.length,
          disabled: unavailable.value || !!assistantConfirmation.value || !editableRows.length
        }
      ]
    })
  )
})
const batchResult = ref(null)
const commonDraft = ref({})
const commonOriginal = ref({})
const commonFields = ref([])
const mumuAdsAvailable = ref(false)
const mumuPending = ref(false)
const instancesActive = computed(() => instances.value.some((row) => row.state !== 'stopped'))
watch(
  commonDraft,
  () => {
    preview.value = null
    previewRevision.value += 1
  },
  { deep: true, flush: 'sync' }
)
const commonLoading = ref(false)
const commonError = ref('')
const commonChanged = computed(() => {
  const keys = new Set([...Object.keys(commonDraft.value), ...Object.keys(commonOriginal.value)])
  return [...keys].some(
    (key) => JSON.stringify(commonDraft.value[key]) !== JSON.stringify(commonOriginal.value[key])
  )
})
const batchChanges = computed(() => {
  if (displayedEditing.value?.kind !== 'batch') return []
  return batchDraft.value.flatMap((row, idx) => {
    const original = displayedEditing.value.originals[idx]
    const settings = Object.fromEntries(
      Object.entries(row).filter(([key, value]) => value !== original[key])
    )
    return Object.keys(settings).length ? [{ idx, settings }] : []
  })
})
const batchSummary = computed(() => {
  const results = batchResult.value?.results || []
  const count = (status) => results.filter((item) => item.status === status).length
  const prefix = batchResult.value?.common_saved ? '通用设置已保存。' : ''
  if (prefix && !results.length) return prefix
  return `${prefix}已更新 ${count('updated')} 个，跳过 ${count('skipped')} 个，失败 ${count('failed')} 个`
})
const assistantConfirmation = ref(null)
const riskAcknowledged = ref(false)
const riskSeconds = ref(5)
const unavailable = computed(
  () => loading.value || !ready.value || !connected.value || busy.value || mumuPending.value
)
const riskReady = computed(
  () =>
    Boolean(assistantConfirmation.value) &&
    riskAcknowledged.value &&
    riskSeconds.value === 0 &&
    !unavailable.value
)
let timer
let riskTimer
let riskStartedAt = 0
let disposed = false
let refreshVersion = 0
const api = () => window.pywebview?.api
const statuses = { stopped: '已停止', starting: '启动中', running: '运行中', stopping: '停止中' }

function relayNotice(instance) {
  if (!instance.token) return '启用中转需要实例 Token'
  if (instance.state === 'stopped') return '实例未连接中转，启动实例后会自动连接'
  if (instance.state === 'starting') return '实例启动中，等待中转连接'
  if (instance.state === 'stopping') return '实例正在停止，中转即将关闭'
  return instance.relay_message || '尚未收到实例的中转连接状态'
}

async function refresh() {
  const version = ++refreshVersion
  const loaded = await managerCall(() => api().get_instances())
  if (!Array.isArray(loaded)) throw new Error('实例列表格式不正确')
  if (disposed || version !== refreshVersion) return
  acceptInstances(loaded)
}

function deviceSettingsAvailable() {
  return ['get_device_settings', 'update_device_settings', 'discover_device_settings'].every(
    (name) => typeof api()?.[name] === 'function'
  )
}

function editDevice(idx) {
  savedNotice.value = ''
  if (
    !deviceSettingsAvailable() ||
    unavailable.value ||
    !instances.value[idx]?.editable ||
    !instances.value[idx]?.path
  )
    return
  const { name, path } = instances.value[idx]
  deviceEditor.value = { idx, target: { name, path }, previousEditor: editing.value }
  editing.value = null
}

function closeDevice() {
  const previous = deviceEditor.value?.previousEditor
  deviceEditor.value = null
  if (!previous) return
  const current = instances.value[previous.idx]
  if (
    current?.editable &&
    current.name === previous.target.name &&
    current.path === previous.target.path
  )
    editing.value = previous
}

function deviceSaved() {
  savedNotice.value = `${deviceEditor.value?.target.name || '实例'}的连接与启动配置已保存，下次启动生效。`
  closeDevice()
  void initialize()
}

function acceptInstances(loaded) {
  selectedKeys.value = selectedKeys.value.filter((key) =>
    loaded.some((instance) => instanceKey(instance) === key)
  )
  instances.value = loaded
  connected.value = true
  if (pageOpening.value) {
    const request = pageOpening.value
    const changed =
      request.kind === 'all'
        ? loaded.length !== request.targets.length ||
          loaded.some(
            (item, idx) =>
              item.name !== request.targets[idx].name || item.path !== request.targets[idx].path
          )
        : !loaded[request.idx]?.can_open_browser ||
          loaded[request.idx].name !== request.target.name ||
          loaded[request.idx].path !== request.target.path
    if (changed) {
      pageOpening.value = null
      error.value = '实例状态或列表已变化，请重新打开实例页面'
    }
  }
  if (deviceEditor.value) {
    const { idx, target } = deviceEditor.value
    const current = loaded[idx]
    if (!current?.editable || current.name !== target.name || current.path !== target.path)
      deviceEditor.value = null
  }
  if (editing.value?.kind === 'batch') {
    if (
      loaded.length !== editing.value.targets.length ||
      loaded.some(
        (item, idx) =>
          item.name !== editing.value.targets[idx].name ||
          item.path !== editing.value.targets[idx].path
      )
    ) {
      editing.value = null
      cancelAssistantConfirmation()
      error.value = '实例列表已变化，请重新打开通用设置或批量配置'
    }
  } else if (editing.value) {
    const current = loaded[editing.value.idx]
    const { target } = editing.value
    if (!current?.editable || current.name !== target.name || current.path !== target.path) {
      editing.value = null
      cancelAssistantConfirmation()
    }
  }
  if (assistantConfirmation.value) {
    const target = assistantConfirmation.value
    if (target.kind === 'batch') {
      if (editing.value !== target.editor) cancelAssistantConfirmation()
    } else {
      const current = loaded[target.idx]
      if (
        editing.value !== target.editor ||
        !current?.editable ||
        current.name !== target.name ||
        current.path !== target.path ||
        (current.ai_assistant_enabled === true) !== target.original
      )
        cancelAssistantConfirmation()
    }
  }
  if (deleting.value) {
    const current = loaded[deleting.value.idx]
    if (
      !current?.editable ||
      current.name !== deleting.value.name ||
      current.path !== deleting.value.path
    )
      deleting.value = null
  }
}

async function initialize() {
  const version = ++refreshVersion
  loading.value = true
  initializationError.value = ''
  error.value = ''
  try {
    await initializeManager(async (loaded) => {
      if (disposed || version !== refreshVersion) return
      acceptInstances(loaded)
      ready.value = true
      await nextTick()
    })
  } catch (failure) {
    if (disposed || version !== refreshVersion) return
    connected.value = false
    initializationError.value = failure?.message || '无法加载实例列表，请重试'
  } finally {
    if (!disposed && version === refreshVersion) loading.value = false
  }
}

async function poll() {
  try {
    if (ready.value && !busy.value && !loading.value) await refresh()
  } catch (failure) {
    connected.value = false
    error.value = failure?.message || '无法读取实例状态，请稍后重试'
  } finally {
    if (!disposed) timer = setTimeout(poll, 1500)
  }
}

onMounted(async () => {
  await initialize()
  if (!disposed) timer = setTimeout(poll, 1500)
})
onUnmounted(() => {
  disposed = true
  clearTimeout(timer)
  cancelAssistantConfirmation()
})

async function execute(action, { waitForUser = false } = {}) {
  if (unavailable.value) return false
  busy.value = true
  error.value = ''
  let succeeded = false
  try {
    // A native dialog waits for the user; a frontend timeout cannot cancel it.
    const result = await (waitForUser ? action() : managerCall(action))
    if (result?.ok === false) throw new Error(result.message)
    succeeded = true
  } catch (failure) {
    error.value = failure?.message || '操作失败，请重试'
  } finally {
    try {
      await refresh()
    } catch (failure) {
      connected.value = false
      error.value = failure?.message || '无法读取实例状态，请稍后重试'
    }
    busy.value = false
  }
  return succeeded
}

function edit(idx, kind) {
  if (unavailable.value || !instances.value[idx]?.editable) return
  savedNotice.value = ''
  draft.value = {
    name: instances.value[idx].name,
    path: instances.value[idx].path,
    relayEnabled: instances.value[idx].relay?.enabled === true,
    relayUsername: instances.value[idx].relay?.username || '',
    relayCredential: '',
    relayPassword: '',
    token: instances.value[idx].token,
    port: instances.value[idx].port,
    ai_assistant_enabled: instances.value[idx].ai_assistant_enabled === true,
    start_automatically: instances.value[idx].start_automatically === true,
    extra_settings_visible: instances.value[idx].extra_settings_visible === true
  }
  editing.value = {
    idx,
    kind,
    target: { name: draft.value.name, path: draft.value.path },
    originalRelay: { ...instances.value[idx].relay },
    originalAssistant: draft.value.ai_assistant_enabled,
    originalAutomatic: draft.value.start_automatically,
    originalExtraSettings: draft.value.extra_settings_visible
  }
}

function clearClosedEditor() {
  if (!editing.value) displayedEditing.value = null
}

const editingBatch = computed(() => editing.value?.kind === 'batch')
const page = computed(() =>
  editingBatch.value ? settingsPage.value : toolsOpen.value ? 'tools' : 'instances'
)
const navigationLocked = computed(
  () =>
    busy.value ||
    mumuPending.value ||
    !!assistantConfirmation.value ||
    (toolsOpen.value && !!tools.value?.busy)
)
const hasPendingSettings = computed(
  () => editingBatch.value && (commonChanged.value || !!batchChanges.value.length)
)

watch(
  page,
  () => {
    if (content.value) content.value.scrollTop = 0
  },
  { flush: 'post' }
)

async function navigate(destination) {
  if (navigationLocked.value || page.value === destination) return
  if (destination !== 'instances' && unavailable.value) return
  if (destination === 'common' || destination === 'batch') {
    settingsPage.value = destination
    if (editingBatch.value) return
    toolsOpen.value = false
    return editBatch()
  }
  if (hasPendingSettings.value) {
    pendingPage.value = destination
    return
  }
  openPage(destination)
}

function openPage(destination) {
  pendingPage.value = null
  if (editingBatch.value) editing.value = null
  toolsOpen.value = destination === 'tools'
  if (toolsOpen.value) toolsLoaded.value = true
}

async function editBatch() {
  if (unavailable.value) return
  error.value = ''
  const originals = instances.value.map((item) => ({
    token: item.token,
    port: item.port,
    ai_assistant_enabled: item.ai_assistant_enabled === true,
    start_automatically: item.start_automatically === true,
    extra_settings_visible: item.extra_settings_visible === true
  }))
  batchDraft.value = originals.map((row) => ({ ...row }))
  batchAiRead.value = false
  editing.value = {
    kind: 'batch',
    originals,
    targets: instances.value.map(({ name, path }) => ({ name, path }))
  }
  preview.value = null
  commonDraft.value = {}
  commonOriginal.value = {}
  mumuAdsAvailable.value = false
  commonError.value = ''
  await loadCommon()
}

async function previewCommon() {
  const editor = editing.value
  const revision = previewRevision.value
  previewLoading.value = true
  try {
    const result = await managerCall(() =>
      api().preview_common_settings({ ...commonDraft.value }, editor.targets)
    )
    if (editing.value === editor && revision === previewRevision.value) preview.value = result
  } catch (failure) {
    error.value = failure?.message || '无法预览通用设置'
  } finally {
    previewLoading.value = false
  }
}
function changeBatchAutomatic(enabled) {
  if (unavailable.value || assistantConfirmation.value) return
  for (let idx = 0; idx < batchDraft.value.length; idx++)
    if (batchEditable(idx)) batchDraft.value[idx].start_automatically = enabled
}
function changeBatchExtraSettings(enabled, idx = null) {
  if (editing.value?.kind !== 'batch' || unavailable.value || assistantConfirmation.value) return
  for (const index of idx === null ? batchDraft.value.map((_, index) => index) : [idx]) {
    if (batchEditable(index)) batchDraft.value[index].extra_settings_visible = enabled
  }
}
async function loadCommon() {
  const editor = editing.value
  commonLoading.value = true
  commonError.value = ''
  try {
    const result = await managerCall(() => api().get_common_settings())
    if (editing.value !== editor) return
    if (!result?.values || !Array.isArray(result.fields)) throw new Error('通用设置格式不正确')
    commonOriginal.value = structuredClone(result.values)
    commonDraft.value = structuredClone(result.values)
    commonFields.value = result.fields
    mumuAdsAvailable.value = result.mumu_ads_available === true
  } catch (failure) {
    if (editing.value === editor) commonError.value = failure?.message || '无法加载通用设置'
  } finally {
    if (editing.value === editor) commonLoading.value = false
  }
}

async function operateMumuAds(action) {
  if (unavailable.value || editing.value?.kind !== 'batch' || !mumuAdsAvailable.value) {
    throw new Error('管理器暂时无法访问 MuMu 设置，请重新打开通用设置。')
  }
  mumuPending.value = true
  try {
    return await managerCall(() => api().mumu_ad_settings(action), 90000)
  } finally {
    mumuPending.value = false
  }
}

function browseCommon(key) {
  const editor = editing.value
  return execute(
    async () => {
      const selected = await api().select_common_path(key, commonDraft.value[key] || '')
      if (selected && editing.value === editor) commonDraft.value[key] = selected
    },
    { waitForUser: true }
  )
}

function selectPath(idx) {
  if (unavailable.value || !instances.value[idx]?.editable) return
  const { name, path } = instances.value[idx]
  return execute(() => api().select_path(idx, { name, path }), { waitForUser: true })
}

async function save() {
  if (!editing.value || unavailable.value || assistantConfirmation.value) return
  const { idx, kind, target, originalAssistant, originalAutomatic, originalExtraSettings } =
    editing.value
  if (kind === 'batch') {
    if (
      commonLoading.value ||
      commonError.value ||
      (!batchChanges.value.length && !commonChanged.value)
    )
      return
    const changes = batchChanges.value
    const targets = editing.value.targets
    const common = commonChanged.value
      ? { values: { ...commonDraft.value }, original: { ...commonOriginal.value } }
      : null
    const succeeded = await execute(async () => {
      const result = common
        ? await api().update_all_settings(changes, targets, common)
        : await api().update_all_settings(changes, targets)
      if (result?.ok !== false) {
        if (!Array.isArray(result?.results))
          throw new Error('保存结果格式不正确，请刷新后检查各实例')
        batchResult.value = result
      }
      return result
    })
    if (succeeded) editing.value = null
    return
  }
  if (kind === 'name') {
    const succeeded = await execute(() => api().rename(idx, draft.value.name, target))
    if (succeeded) editing.value = null
    return
  }
  const settings = { token: draft.value.token, port: draft.value.port }
  const { originalRelay } = editing.value
  const { relayEnabled, relayUsername, relayCredential, relayPassword } = draft.value
  if (draft.value.token && relayEnabled) {
    if (
      !originalRelay.enabled ||
      relayUsername !== originalRelay.username ||
      relayCredential ||
      relayPassword
    )
      settings.relay = {
        enabled: true,
        username: relayUsername,
        credential: relayCredential,
        password: relayPassword
      }
  } else if (originalRelay.enabled) {
    settings.relay = { enabled: false }
  }
  if (draft.value.ai_assistant_enabled !== originalAssistant)
    settings.ai_assistant_enabled = draft.value.ai_assistant_enabled
  if (draft.value.start_automatically !== originalAutomatic)
    settings.start_automatically = draft.value.start_automatically
  if (draft.value.extra_settings_visible !== originalExtraSettings)
    settings.extra_settings_visible = draft.value.extra_settings_visible
  const succeeded = await execute(() => api().update_settings(idx, settings, target))
  if (succeeded) {
    if (settings.relay)
      savedNotice.value = settings.relay.enabled
        ? `已保存「${target.name}」的中转设置。启动实例后，可在实例卡片查看连接状态和链接。`
        : `已关闭「${target.name}」的中转。`
    editing.value = null
  }
}

async function changeAssistant(enabled) {
  if (
    editing.value?.kind !== 'settings' ||
    unavailable.value ||
    assistantConfirmation.value ||
    enabled === draft.value.ai_assistant_enabled
  )
    return
  if (!enabled) {
    draft.value.ai_assistant_enabled = false
    return
  }
  const { idx } = editing.value
  const current = instances.value[idx]
  if (!current?.editable) return
  await readAssistantRisk({
    idx,
    name: current.name,
    path: current.path,
    original: current.ai_assistant_enabled === true,
    editor: editing.value
  })
}

function batchEditable(idx) {
  return Boolean(instances.value[idx]?.editable && instances.value[idx]?.path)
}

async function changeBatchAssistant(enabled, idx = null) {
  if (editing.value?.kind !== 'batch' || unavailable.value || assistantConfirmation.value) return
  const rows = (idx === null ? batchDraft.value.map((_, index) => index) : [idx]).filter(
    (index) => batchEditable(index) && batchDraft.value[index].ai_assistant_enabled !== enabled
  )
  if (!rows.length) return
  if (!enabled || batchAiRead.value) {
    for (const index of rows) batchDraft.value[index].ai_assistant_enabled = enabled
    return
  }
  await readAssistantRisk({
    kind: 'batch',
    rows,
    name: `全部 ${editing.value.targets.length} 个实例（运行中的实例跳过）`,
    editor: editing.value
  })
}

async function readAssistantRisk(target) {
  assistantConfirmation.value = target
  const pending = assistantConfirmation.value
  riskAcknowledged.value = false
  riskSeconds.value = 5
  await nextTick()
  if (assistantConfirmation.value !== pending) return
  riskStartedAt = performance.now()
  riskTimer = setInterval(() => {
    riskSeconds.value = Math.max(0, Math.ceil((5000 - (performance.now() - riskStartedAt)) / 1000))
    if (riskSeconds.value === 0) clearInterval(riskTimer)
  }, 100)
}

function cancelAssistantConfirmation() {
  clearInterval(riskTimer)
  assistantConfirmation.value = null
  riskAcknowledged.value = false
  riskSeconds.value = 5
}

function confirmAssistantChange() {
  if (!riskReady.value || performance.now() - riskStartedAt < 5000) return false
  const target = assistantConfirmation.value
  if (target.kind === 'batch' && editing.value === target.editor) {
    batchAiRead.value = true
    for (const idx of target.rows) {
      if (batchEditable(idx)) batchDraft.value[idx].ai_assistant_enabled = true
    }
  } else if (editing.value?.kind === 'settings' && editing.value === target.editor)
    draft.value.ai_assistant_enabled = true
  cancelAssistantConfirmation()
  return false
}

function confirmBulk(action) {
  if (unavailable.value) return
  confirmation.value = action
}

async function applyBulk() {
  const action = confirmation.value
  confirmation.value = null
  await execute(() => api()[action === 'start' ? 'start_all' : 'stop_all']())
}

function lifecycle(idx) {
  const instance = instances.value[idx]
  if (instance.state === 'stopped' ? !instance.can_start : !instance.can_stop) return
  const target = { name: instance.name, path: instance.path }
  execute(() => api()[instance.state === 'stopped' ? 'start' : 'stop'](idx, target))
}

function openInstancePage(idx) {
  const instance = instances.value[idx]
  if (unavailable.value || pageOpening.value || !instance?.can_open_browser) return
  const target = { name: instance.name, path: instance.path }
  return dispatchPages({ kind: 'one', idx, target })
}

function openAllInstancePages() {
  if (
    unavailable.value ||
    pageOpening.value ||
    !instances.value.some((item) => item.can_open_browser)
  )
    return
  const targets = instances.value.map(({ name, path }) => ({ name, path }))
  return dispatchPages({ kind: 'all', targets })
}

function dispatchPages(request, mode, remember = false) {
  pageResult.value = null
  return execute(async () => {
    const result =
      request.kind === 'all'
        ? await api().open_instance_pages(request.targets, ...(mode ? [mode, remember] : []))
        : await api().open_instance_page(
            request.idx,
            request.target,
            ...(mode ? [mode, remember] : [])
          )
    if (result?.needs_mode && !mode) {
      pageMode.value = 'browser'
      rememberPageMode.value = false
      pageOpening.value = request
      return { ok: true }
    }
    if (Array.isArray(result?.results)) pageResult.value = result.results
    if (result?.ok === false && result?.results && !result.message)
      return { ...result, message: '部分页面未能打开，请查看逐实例结果' }
    return result
  })
}

function confirmPageMode() {
  if (unavailable.value || !pageOpening.value) return false
  const request = pageOpening.value
  pageOpening.value = null
  void dispatchPages(request, pageMode.value, rememberPageMode.value)
  return false
}

function confirmDelete(idx) {
  if (unavailable.value || !instances.value[idx].editable) return
  const { name, path } = instances.value[idx]
  deleting.value = { idx, name, path }
}

async function applyDelete() {
  const target = deleting.value
  deleting.value = null
  if (!target) return
  await execute(() => api().remove(target.idx, { name: target.name, path: target.path }))
}

function addInstance() {
  return execute(() => api().add('新实例', null))
}
</script>

<template>
  <div class="manager-layout" :data-manager-ready="ready">
    <ManagerNavigation
      :page="page"
      :disabled="navigationLocked"
      :unavailable="unavailable"
      :common-changed="editingBatch && commonChanged"
      :batch-changed="editingBatch && !!batchChanges.length"
      :tools-changed="!!tools?.networkDirty"
      @navigate="navigate"
    >
      <template #appearance><slot name="appearance" /></template>
    </ManagerNavigation>
    <main ref="content" class="manager-content">
      <div class="mower-list">
        <div
          v-if="initializationError || error || batchResult || pageResult"
          class="manager-feedback"
        >
          <n-alert v-if="initializationError" type="error">
            <div>{{ initializationError }}</div>
            <n-button size="small" @click="initialize">重新加载</n-button>
          </n-alert>
          <n-alert v-if="error" type="warning" closable @close="error = ''">{{ error }}</n-alert>
          <n-alert
            v-if="pageResult"
            :title="pageSummary"
            :type="pageResult.some((item) => item.status === 'failed') ? 'error' : 'info'"
            closable
            @close="pageResult = null"
          >
            <ul v-if="pageResult.some((item) => item.status !== 'opened')" class="batch-results">
              <li
                v-for="item in pageResult.filter((item) => item.status !== 'opened')"
                :key="item.idx"
              >
                {{ item.name }}：{{ item.message }}
              </li>
            </ul>
          </n-alert>
          <n-alert
            v-if="batchResult"
            :title="batchSummary"
            :type="
              batchResult.results.some((item) => item.status === 'failed')
                ? 'error'
                : batchResult.results.some((item) => item.status === 'skipped')
                  ? 'warning'
                  : 'success'
            "
            closable
            @close="batchResult = null"
          >
            <ul
              v-if="batchResult.results.some((item) => item.status !== 'updated')"
              class="batch-results"
            >
              <li
                v-for="item in batchResult.results.filter((item) => item.status !== 'updated')"
                :key="item.idx"
              >
                {{ item.name }}：{{ item.message }}
              </li>
            </ul>
          </n-alert>
        </div>
        <n-alert v-if="savedNotice" type="success" closable @close="savedNotice = ''">{{
          savedNotice
        }}</n-alert>
        <template v-if="page === 'instances'">
          <div class="manager-heading">
            <div class="heading-copy">
              <h1>实例列表</h1>
              <p v-if="ready">
                {{ instances.length }} 个实例 ·
                {{ instances.filter((item) => item.state === 'running').length }} 个运行中
              </p>
              <p v-else>{{ loading ? '正在加载实例列表…' : '实例列表未加载' }}</p>
            </div>
            <div class="heading-actions">
              <n-button type="primary" :disabled="unavailable" @click="addInstance"
                ><template #icon
                  ><n-icon><plus-icon /></n-icon></template
                >添加实例</n-button
              >
            </div>
          </div>
          <div class="list-controls">
            <div class="workspace-toolbar">
              <n-input
                v-model:value="search"
                class="instance-search"
                clearable
                placeholder="搜索实例名称、目录或端口"
                aria-label="搜索实例"
              >
                <template #prefix
                  ><n-icon><SearchIcon /></n-icon
                ></template>
              </n-input>
              <n-dropdown
                trigger="click"
                :options="[
                  {
                    label: '启动全部可启动实例',
                    key: 'start',
                    disabled: unavailable || !instances.some((item) => item.can_start)
                  },
                  {
                    label: '打开全部实例页面',
                    key: 'pages',
                    disabled: unavailable || !instances.some((item) => item.can_open_browser)
                  },
                  {
                    label: '停止全部运行实例',
                    key: 'stop',
                    disabled: unavailable || !instances.some((item) => item.can_stop)
                  }
                ]"
                @select="handleGlobalAction"
              >
                <n-button :disabled="unavailable" aria-label="全部实例操作"
                  ><template #icon
                    ><n-icon><MoreIcon /></n-icon></template
                  >全部操作</n-button
                >
              </n-dropdown>
            </div>
            <div class="instance-filters" role="group" aria-label="筛选实例状态">
              <n-button
                v-for="filter in [
                  { key: 'all', label: '全部', count: instances.length },
                  {
                    key: 'running',
                    label: '运行中',
                    count: instances.filter((item) => item.state === 'running').length
                  },
                  {
                    key: 'stopped',
                    label: '已停止',
                    count: instances.filter((item) => item.state === 'stopped').length
                  },
                  {
                    key: 'attention',
                    label: '需处理',
                    count: instances.filter(needsAttention).length
                  }
                ]"
                :key="filter.key"
                size="small"
                :type="stateFilter === filter.key ? 'primary' : 'default'"
                :secondary="stateFilter === filter.key"
                :quaternary="stateFilter !== filter.key"
                :aria-pressed="stateFilter === filter.key"
                @click="stateFilter = filter.key"
              >
                {{ filter.label }} <span class="filter-count">{{ filter.count }}</span>
              </n-button>
              <span class="visible-count">显示 {{ visibleInstances.length }} 个实例</span>
            </div>
          </div>
          <div class="selection-toolbar">
            <n-checkbox
              :checked="allVisibleSelected"
              :indeterminate="visibleSelectedCount > 0 && !allVisibleSelected"
              :disabled="unavailable || !visibleInstances.length"
              aria-label="全选当前筛选的实例"
              @update:checked="selectVisible"
              >全选当前列表</n-checkbox
            >
            <template v-if="selectedInstances.length">
              <span class="selection-count"
                >已选 {{ selectedInstances.length }} 项<span
                  v-if="selectedInstances.length > visibleSelectedCount"
                  >（{{ selectedInstances.length - visibleSelectedCount }} 项在筛选外）</span
                ></span
              >
              <n-button
                size="small"
                :disabled="
                  unavailable ||
                  !selectedInstances.some((item) => item.can_start) ||
                  typeof api()?.control_instances !== 'function'
                "
                @click="confirmSelected('start')"
                >启动所选</n-button
              >
              <n-button
                size="small"
                :disabled="
                  unavailable ||
                  !selectedInstances.some((item) => item.can_stop) ||
                  typeof api()?.control_instances !== 'function'
                "
                @click="confirmSelected('stop')"
                >停止所选</n-button
              >
              <n-button text size="small" :disabled="unavailable" @click="selectedKeys = []"
                >清除选择</n-button
              >
            </template>
            <n-text v-else depth="3" class="selection-hint">勾选实例后可批量启动或停止</n-text>
          </div>
          <n-alert
            v-if="selectedResult"
            :type="
              selectedResult.results.some((row) => row.status === 'failed') ? 'warning' : 'success'
            "
            :title="selectionSummary"
            closable
            @close="selectedResult = null"
          >
            <ul class="batch-results">
              <li v-for="row in selectedResult.results" :key="row.idx">
                {{ row.name }}：{{ row.message }}
              </li>
            </ul>
          </n-alert>
          <n-skeleton v-if="loading" :height="140" />
          <div v-else-if="visibleInstances.length" class="instance-list" aria-label="实例列表">
            <div class="instance-list-header" aria-hidden="true">
              <span></span><span>实例 / 保存目录</span><span>状态</span><span>运行配置</span
              ><span class="actions-column">操作</span>
            </div>
            <article
              v-for="{ instance, idx } in visibleInstances"
              :key="instanceKey(instance)"
              class="instance-row"
              :class="{ 'instance-row-selected': selectedKeys.includes(instanceKey(instance)) }"
              :aria-label="instance.name"
            >
              <n-checkbox
                :checked="selectedKeys.includes(instanceKey(instance))"
                :disabled="unavailable"
                :aria-label="`选择 ${instance.name}`"
                @update:checked="(checked) => selectInstance(instance, checked)"
              />
              <div class="instance-identity">
                <strong class="instance-name">{{ instance.name }}</strong>
                <span class="folder-content" :data-tip="instance.path">{{
                  instance.path || '未选择保存目录'
                }}</span>
                <n-a
                  v-if="instance.relay_url"
                  :href="instance.relay_url"
                  target="_blank"
                  rel="noopener noreferrer"
                  >中转已连接 · 打开链接</n-a
                >
                <span v-else-if="instance.relay?.enabled" class="relay-notice">{{
                  relayNotice(instance)
                }}</span>
                <div v-if="needsAttention(instance) && instance.reason" class="reason">
                  {{ instance.reason }}
                </div>
              </div>
              <div class="instance-status">
                <n-tag
                  size="small"
                  :bordered="false"
                  :type="
                    needsAttention(instance)
                      ? 'warning'
                      : instance.state === 'running'
                        ? 'success'
                        : 'default'
                  "
                  >{{ statuses[instance.state] || '状态未知' }}</n-tag
                >
              </div>
              <div class="instance-meta">
                <span>端口 {{ instance.port || '随机' }}</span
                ><span>{{ instance.start_automatically ? '启动后自动执行' : '手动开始任务' }}</span>
              </div>
              <div class="instance-actions">
                <n-button
                  size="small"
                  :disabled="unavailable || !instance.can_open_browser"
                  :aria-label="`${instance.name} 打开实例页面`"
                  @click="openInstancePage(idx)"
                  >打开页面</n-button
                >
                <n-button
                  :type="instance.state === 'stopped' ? 'primary' : 'default'"
                  :secondary="instance.state === 'stopped'"
                  size="small"
                  :disabled="
                    unavailable ||
                    (instance.state === 'stopped' ? !instance.can_start : !instance.can_stop)
                  "
                  :aria-label="`${instance.state === 'stopped' ? '启动' : '停止'} ${instance.name}`"
                  @click="lifecycle(idx)"
                >
                  <template #icon
                    ><n-icon
                      ><play-icon v-if="instance.state === 'stopped'" /><stop-icon v-else /></n-icon
                  ></template>
                  {{ instance.state === 'stopped' ? '启动' : '停止' }}
                </n-button>
                <n-button
                  v-if="deviceSettingsAvailable()"
                  size="small"
                  :disabled="unavailable || !instance.editable || !instance.path"
                  v-bind="
                    tipProps(
                      instance.editable
                        ? '配置设备连接与启动方式'
                        : '请先停止此 Mower 实例，再修改连接配置'
                    )
                  "
                  @click="editDevice(idx)"
                  >连接与启动</n-button
                >
                <n-dropdown
                  trigger="click"
                  :options="instanceMenu(instance)"
                  @select="(key) => handleInstanceMenu(key, idx)"
                >
                  <n-button
                    quaternary
                    size="small"
                    :disabled="unavailable"
                    :aria-label="`${instance.name} 更多操作`"
                    ><template #icon
                      ><n-icon><MoreIcon /></n-icon></template
                  ></n-button>
                </n-dropdown>
              </div>
            </article>
          </div>
          <n-empty
            v-else-if="ready"
            class="instance-empty"
            :description="
              instances.length ? '没有符合条件的实例' : '添加第一个实例，开始管理设备与任务'
            "
          >
            <template #extra
              ><n-button v-if="instances.length" @click="clearFilters">清除筛选</n-button
              ><n-button v-else type="primary" :disabled="unavailable" @click="addInstance"
                >添加实例</n-button
              ></template
            >
          </n-empty>
        </template>
        <template v-else-if="editingBatch">
          <div class="manager-heading">
            <div class="heading-copy" v-if="page === 'common'">
              <h1>通用设置</h1>
              <p>下次启动实例时生效。实例单独设置的参数优先。</p>
            </div>
            <div class="heading-copy" v-else>
              <h1>批量配置</h1>
              <p>
                共
                {{ displayedEditing.targets.length }}
                个实例。勾选表头可批量修改，保存时跳过运行中的实例。
              </p>
            </div>
            <n-button
              v-if="page === 'common'"
              :disabled="unavailable || commonLoading || !!commonError || previewLoading"
              :loading="previewLoading"
              @click="previewCommon"
              >预览生效范围</n-button
            >
          </div>
          <n-skeleton v-if="commonLoading" :height="44" />
          <n-alert v-else-if="commonError" type="error">
            {{ commonError }}
            <template #action><n-button @click="loadCommon">重新加载</n-button></template>
          </n-alert>

          <div v-show="page === 'common'" class="manager-settings settings-shell">
            <div v-if="preview" class="preview-results" aria-live="polite">
              <span>当前 {{ displayedEditing.targets.length }} 个实例及以后新增的实例</span>

              <p>
                以下通用值在下次受管理启动时生效；独立配置保留本实例的连接和页面等待参数，已运行实例保留当前值。
              </p>
              <details v-for="row in preview.rows" :key="row.idx" :open="row.warnings.length > 0">
                <summary>
                  {{ row.name }} · {{ row.fields.length }} 项<span v-if="row.warnings.length">
                    · 需要检查</span
                  >
                </summary>
                <p v-for="message in row.warnings" :key="message" class="reason">{{ message }}</p>
                <ul>
                  <li v-for="field in row.fields" :key="field.label">
                    {{ field.label }}：{{ field.before ?? '实例默认值' }} → {{ field.after }}
                  </li>
                </ul>
              </details>
            </div>
            <common-settings
              v-if="!commonLoading && !commonError"
              v-model:values="commonDraft"
              :fields="commonFields"
              :disabled="unavailable || !!assistantConfirmation"
              @browse="browseCommon"
            />
            <details v-if="mumuAdsAvailable" class="global-settings">
              <summary>MuMu 全局设置（确认后立即生效）</summary>
              <n-dialog-provider>
                <MumuAdSettings
                  :operate="operateMumuAds"
                  :disabled="unavailable || instancesActive || !!assistantConfirmation"
                  :description="instancesActive ? '请先停止管理器中的实例并退出 MuMu。' : ''"
                />
              </n-dialog-provider>
            </details>
          </div>
          <div v-show="page === 'batch'" class="batch-settings">
            <div class="batch-table-scroll">
              <table class="batch-table">
                <colgroup>
                  <col class="batch-name-col" />
                  <col class="batch-token-col" />
                  <col class="batch-port-col" />
                  <col class="batch-ai-col" />
                  <col class="batch-autostart-col" />
                  <col class="batch-updates-col" />
                </colgroup>
                <thead>
                  <tr>
                    <th scope="col">实例名称</th>
                    <th scope="col">Token</th>
                    <th scope="col">端口</th>
                    <th v-for="column in batchBooleanColumns" :key="column.key" scope="col">
                      <n-checkbox
                        :checked="batchSelection[column.key].checked"
                        :indeterminate="batchSelection[column.key].indeterminate"
                        :disabled="batchSelection[column.key].disabled"
                        :aria-label="`批量设置${column.label}`"
                        @update:checked="(enabled) => column.change(enabled)"
                        >{{ column.label }}</n-checkbox
                      >
                    </th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="(row, idx) in batchDraft" :key="idx">
                    <th scope="row">
                      <span class="batch-instance-name">{{
                        displayedEditing.targets[idx].name
                      }}</span>
                      <n-tag size="small" :type="batchEditable(idx) ? 'default' : 'warning'">{{
                        statuses[instances[idx]?.state] || '不可编辑'
                      }}</n-tag>
                    </th>
                    <td>
                      <n-input
                        v-model:value="row.token"
                        type="password"
                        show-password-on="click"
                        placeholder="未设置"
                        :disabled="unavailable || !batchEditable(idx)"
                        :input-props="{
                          'aria-label': `${displayedEditing.targets[idx].name} Token`
                        }"
                      />
                    </td>
                    <td>
                      <n-input-number
                        v-model:value="row.port"
                        :min="1"
                        :max="65535"
                        :precision="0"
                        placeholder="随机"
                        clearable
                        :disabled="unavailable || !batchEditable(idx)"
                        :input-props="{
                          'aria-label': `${displayedEditing.targets[idx].name} 端口`
                        }"
                      />
                    </td>
                    <td>
                      <n-checkbox
                        :checked="row.ai_assistant_enabled"
                        :disabled="unavailable || !batchEditable(idx) || !!assistantConfirmation"
                        :aria-disabled="
                          unavailable || !batchEditable(idx) || !!assistantConfirmation
                        "
                        :aria-label="`${displayedEditing.targets[idx].name} AI 助手`"
                        @update:checked="(enabled) => changeBatchAssistant(enabled, idx)"
                      />
                    </td>
                    <td>
                      <n-checkbox
                        v-model:checked="row.start_automatically"
                        :disabled="unavailable || !batchEditable(idx) || !!assistantConfirmation"
                        :aria-label="`${displayedEditing.targets[idx].name} 启动后自动开始任务`"
                      />
                    </td>
                    <td>
                      <n-checkbox
                        :checked="row.extra_settings_visible"
                        :disabled="unavailable || !batchEditable(idx) || !!assistantConfirmation"
                        :aria-label="`${displayedEditing.targets[idx].name} 更新与维护`"
                        @update:checked="(enabled) => changeBatchExtraSettings(enabled, idx)"
                      />
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>

            <p class="section-description">
              「更新与维护」控制实例页面的网络、更新与数据维护权限，下次启动生效。管理器保留维护权限。
            </p>
          </div>
          <footer class="settings-save">
            <span class="batch-change-count" aria-live="polite">
              <template v-if="hasPendingSettings">
                {{ commonChanged ? '通用设置已修改' : ''
                }}{{ commonChanged && batchChanges.length ? ' · ' : ''
                }}{{ batchChanges.length ? '已修改 ' + batchChanges.length + ' 个实例' : '' }}
              </template>
              <template v-else>暂无修改</template>
            </span>
            <n-button :disabled="navigationLocked" @click="navigate('instances')"
              >返回列表</n-button
            >
            <n-button
              type="primary"
              :loading="busy"
              :disabled="
                unavailable ||
                !!assistantConfirmation ||
                commonLoading ||
                !!commonError ||
                !hasPendingSettings
              "
              @click="save"
              >保存修改</n-button
            >
          </footer>
        </template>
        <section
          v-if="toolsLoaded"
          v-show="page === 'tools'"
          class="manager-settings settings-shell"
        >
          <div class="manager-heading">
            <div class="heading-copy">
              <h1>维护工具</h1>
              <p>管理网络代理、软件和资源更新，清理实例文件。</p>
            </div>
          </div>
          <manager-tools ref="tools" :api="api()" />
        </section>
      </div>
    </main>
    <n-modal
      :show="!!pendingPage"
      preset="dialog"
      title="放弃未保存的修改？"
      positive-text="放弃修改"
      negative-text="继续编辑"
      @positive-click="openPage(pendingPage)"
      @negative-click="pendingPage = null"
      @update:show="
        (show) => {
          if (!show) pendingPage = null
        }
      "
    >
      通用设置和批量配置共用一次保存。离开前请确认是否放弃这两页的修改。
    </n-modal>
    <n-modal
      :show="!!selectedConfirmation"
      preset="dialog"
      :title="displayedSelection?.action === 'start' ? '启动所选实例？' : '停止所选实例？'"
      positive-text="确认操作"
      negative-text="取消"
      @positive-click="applySelected"
      @negative-click="selectedConfirmation = null"
      @close="selectedConfirmation = null"
      @update:show="
        (show) => {
          if (!show) selectedConfirmation = null
        }
      "
    >
      <p>
        仅操作以下 {{ displayedSelection?.targets.length }} 个实例{{
          displayedSelection?.action === 'stop'
            ? '，停止会结束这些实例正在进行的自动化'
            : '，不符合启动条件的实例将跳过'
        }}。
      </p>
      <ul class="batch-results">
        <li v-for="target in displayedSelection?.targets" :key="target.idx">{{ target.name }}</li>
      </ul>
    </n-modal>
    <n-modal
      :show="!!deviceEditor"
      preset="card"
      class="settings-shell"
      :title="`${deviceEditor?.target.name || ''} · 连接与启动`"
      :style="{ width: 'min(960px, calc(100vw - 24px))' }"
      @update:show="
        (show) => {
          if (!show) closeDevice()
        }
      "
    >
      <device-settings-editor
        v-if="deviceEditor"
        :key="`${deviceEditor.target.name}:${deviceEditor.target.path}`"
        :api="api()"
        :idx="deviceEditor.idx"
        :target="deviceEditor.target"
        @saved="deviceSaved"
      />
    </n-modal>
    <n-modal
      :show="!!confirmation"
      preset="dialog"
      :title="confirmation === 'start' ? '打开全部可启动实例？' : '关闭全部运行实例？'"
      positive-text="确认"
      negative-text="取消"
      @positive-click="applyBulk"
      @negative-click="confirmation = null"
      @close="confirmation = null"
      @update:show="
        (show) => {
          if (!show) confirmation = null
        }
      "
    >
      {{
        confirmation === 'start'
          ? '仅启动当前允许启动的实例；运行中、未选择目录或端口不可用的实例不会启动。'
          : '运行中的实例将退出，正在进行的自动化也会停止。'
      }}
    </n-modal>
    <n-modal
      :show="!!deleting"
      preset="dialog"
      type="error"
      title="删除实例"
      positive-text="删除"
      negative-text="取消"
      @positive-click="applyDelete"
      @negative-click="deleting = null"
      @close="deleting = null"
      @update:show="
        (show) => {
          if (!show) deleting = null
        }
      "
    >
      <p class="delete-notice">是否确认删除“{{ deleting?.name }}”？</p>
      <p>仅从多开管理器移除该实例，不删除保存目录中的文件。</p>
    </n-modal>
    <n-modal
      :show="!!editing && !editingBatch"
      preset="card"
      :title="
        displayedEditing?.kind === 'name'
          ? '实例名称'
          : (displayedEditing?.target?.name || '') + ' · 实例配置'
      "
      class="settings-dialog"
      :style="{
        width:
          displayedEditing?.kind === 'name'
            ? 'min(460px, calc(100vw - 24px))'
            : 'min(680px, calc(100vw - 24px))'
      }"
      :mask-closable="!busy && !mumuPending && !assistantConfirmation"
      :closable="!busy && !mumuPending && !assistantConfirmation"
      :close-on-esc="!busy && !mumuPending && !assistantConfirmation"
      @after-leave="clearClosedEditor"
      @update:show="
        (show) => {
          if (!show) editing = null
        }
      "
    >
      <div class="settings-content">
        <n-alert v-if="error" type="error" class="dialog-error">{{ error }}</n-alert>
        <n-form v-if="displayedEditing && displayedEditing.kind !== 'batch'" label-placement="top">
          <n-form-item v-if="displayedEditing.kind === 'name'" label="实例名称"
            ><n-input v-model:value="draft.name" :disabled="unavailable"
          /></n-form-item>
          <template v-else>
            <div class="settings-shell settings-stack">
              <SettingsGroup
                title="访问设置"
                description="设置 Token 后默认监听所有 IPv4 地址。可在实例保存目录的 config/web-bind.txt 中填写 127.0.0.1 限制为本机直连，或填写本机的局域网或 VPN 地址。下次启动实例时生效。"
              >
                <SettingsRow label="Token" description="用于验证访问身份，请妥善保管。"
                  ><n-input
                    v-model:value="draft.token"
                    :input-props="{ 'aria-label': 'Token' }"
                    type="password"
                    show-password-on="click"
                    placeholder="未设置"
                    :disabled="unavailable"
                /></SettingsRow>
                <SettingsRow label="端口"
                  ><n-input-number
                    v-model:value="draft.port"
                    :input-props="{ 'aria-label': '端口' }"
                    :min="1"
                    :max="65535"
                    :precision="0"
                    placeholder="随机"
                    clearable
                    :disabled="unavailable"
                /></SettingsRow>
                <SettingsRow
                  label="远程访问（中转）"
                  :description="draft.token ? '' : '请先设置 Token。'"
                >
                  <n-switch
                    @update:value="draft.relayEnabled = $event"
                    :value="!!draft.token && draft.relayEnabled"
                    aria-label="启用中转"
                    :disabled="unavailable || !draft.token"
                  />
                </SettingsRow>
                <template v-if="draft.token && draft.relayEnabled">
                  <SettingsRow label="中转凭据">
                    <n-input
                      v-model:value="draft.relayCredential"
                      :input-props="{ 'aria-label': '中转凭据' }"
                      type="password"
                      show-password-on="click"
                      :placeholder="
                        displayedEditing.originalRelay.credential_saved
                          ? '留空继续使用已保存凭据'
                          : '管理员发放的中转凭据'
                      "
                      :disabled="unavailable"
                    />
                  </SettingsRow>
                  <SettingsRow label="登录用户名">
                    <n-input
                      v-model:value="draft.relayUsername"
                      :input-props="{ 'aria-label': '登录用户名' }"
                      :maxlength="64"
                      :disabled="unavailable"
                    />
                  </SettingsRow>
                  <SettingsRow label="登录密码">
                    <n-input
                      v-model:value="draft.relayPassword"
                      type="password"
                      show-password-on="click"
                      :input-props="{ autocomplete: 'new-password', 'aria-label': '登录密码' }"
                      :placeholder="
                        displayedEditing.originalRelay.password_saved
                          ? '留空继续使用已保存密码'
                          : '设置登录密码'
                      "
                      :disabled="unavailable"
                    />
                  </SettingsRow>
                </template>
              </SettingsGroup>
              <SettingsGroup title="运行与权限">
                <SettingsRow label="Mower AI 助手">
                  <n-switch
                    :value="draft.ai_assistant_enabled"
                    aria-label="Mower AI 助手"
                    :disabled="unavailable || !!assistantConfirmation"
                    @update:value="changeAssistant"
                  />
                </SettingsRow>
                <SettingsRow label="启动后自动开始任务"
                  ><n-switch
                    v-model:value="draft.start_automatically"
                    aria-label="启动后自动开始任务"
                    :disabled="unavailable || !!assistantConfirmation"
                /></SettingsRow>
                <SettingsRow
                  label="更新与维护"
                  description="下次启动时生效。开启后，实例页面和中转访问均可使用网络、更新与数据维护功能。关闭后仅管理器可执行维护。"
                >
                  <n-switch
                    v-model:value="draft.extra_settings_visible"
                    aria-label="更新与维护"
                    :disabled="unavailable || !!assistantConfirmation"
                  />
                </SettingsRow>
                <SettingsRow v-if="deviceSettingsAvailable()" label="连接与启动">
                  <n-button
                    :disabled="unavailable || !!assistantConfirmation"
                    @click="editDevice(displayedEditing.idx)"
                    >配置连接、启动与运行参数</n-button
                  >
                </SettingsRow>
              </SettingsGroup>
            </div>
          </template>
        </n-form>
      </div>
      <template #footer
        ><div class="dialog-actions">
          <n-button :disabled="busy || mumuPending" @click="editing = null">取消</n-button>
          <n-button
            type="primary"
            :disabled="unavailable || !!assistantConfirmation"
            :loading="busy"
            @click="save"
            >保存</n-button
          >
        </div></template
      >
    </n-modal>
    <n-modal
      :show="!!pageOpening"
      preset="dialog"
      title="选择实例页面打开方式"
      positive-text="打开"
      negative-text="取消"
      :positive-button-props="{ disabled: unavailable }"
      @positive-click="confirmPageMode"
      @negative-click="pageOpening = null"
      @close="pageOpening = null"
      @update:show="
        (show) => {
          if (!show) pageOpening = null
        }
      "
    >
      <p>请选择本次打开方式。勾选“记住我的选择”后，下次直接使用，也可在“通用设置”中修改。</p>
      <n-radio-group v-model:value="pageMode" aria-label="实例页面打开方式">
        <n-space vertical>
          <n-radio value="browser">外部默认浏览器</n-radio>
          <n-radio value="webview">内置 WebView</n-radio>
        </n-space>
      </n-radio-group>
      <n-checkbox v-model:checked="rememberPageMode" class="remember-page-mode"
        >记住我的选择</n-checkbox
      >
    </n-modal>
    <n-modal
      :show="!!assistantConfirmation"
      preset="dialog"
      type="warning"
      :title="
        assistantConfirmation?.kind === 'batch'
          ? '批量开启 Mower AI 助手前请阅读'
          : '开启 Mower AI 助手前请阅读'
      "
      :positive-text="riskSeconds > 0 ? `同意开启（${riskSeconds} 秒）` : '同意开启'"
      negative-text="取消"
      :positive-button-props="{ disabled: !riskReady }"
      @positive-click="confirmAssistantChange"
      @negative-click="cancelAssistantConfirmation"
      @close="cancelAssistantConfirmation"
      @update:show="
        (show) => {
          if (!show) cancelAssistantConfirmation()
        }
      "
    >
      <div class="ai-risk-content">
        <p>
          {{ assistantConfirmation?.kind === 'batch' ? '范围' : '实例' }}：{{
            assistantConfirmation?.name
          }}
        </p>
        <n-alert type="error" title="数据与隐私风险" class="ai-risk-notice">
          <template #icon
            ><n-icon><warning-icon /></n-icon
          ></template>
          <p>
            Mower AI
            助手可通过工具读取日志、配置、排班等本地信息，并将对话内容及工具读取结果发送至已配置的模型服务。
          </p>
          <p>
            多开实例不等同于数据隔离。工具访问范围或权限限制不当时，可能泄露当前实例、其他实例或他人的敏感信息，请仅向可信用户开放。
          </p>
        </n-alert>
        <p>对话可能产生模型调用费用；助手支持数据查询和部分配置操作，请人工核对回答及操作结果。</p>
        <p>此选择仅影响当前实例的助手对话，不影响模型服务配置、诊断分析或验证码处理。</p>
      </div>
      <n-checkbox v-model:checked="riskAcknowledged">我已阅读并了解上述风险</n-checkbox>
    </n-modal>
  </div>
</template>

<style scoped>
.manager-layout {
  display: grid;
  height: 100%;
  grid-template-columns: 192px minmax(0, 1fr);
  grid-template-rows: minmax(0, 1fr);
  color: var(--mower-text);
  background: var(--mower-surface);
}
.manager-content {
  overflow: auto;
  scrollbar-gutter: stable;
  scroll-padding-bottom: 100px;
  min-width: 0;
  min-height: 0;
}
.mower-list {
  box-sizing: border-box;
  width: 100%;
  max-width: 1220px;
  margin: 0 auto;
  padding: 28px clamp(20px, 3vw, 44px) 0;
  -webkit-font-smoothing: antialiased;
  min-height: 100%;
  display: flex;
  flex-direction: column;
  gap: 16px;
}
.manager-settings {
  display: flex;
  flex-direction: column;
  gap: 20px;
  padding-bottom: 16px;
}
.settings-save {
  position: sticky;
  z-index: 5;
  bottom: 0;
  display: flex;
  align-items: center;
  gap: 10px;
  margin-top: auto;
  padding: 12px 0 16px;
  border-top: 1px solid var(--mower-border);
  background: var(--mower-surface);
}
.list-controls {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}
.batch-settings {
  min-width: 0;
}
.batch-settings .section-description {
  margin-top: 14px;
  font-size: 13px;
}
@media (max-width: 1040px) {
  .manager-layout {
    grid-template-columns: minmax(0, 1fr);
    grid-template-rows: auto minmax(0, 1fr);
  }
  .mower-list {
    padding-top: 20px;
  }
}
@media (max-width: 750px) {
  .mower-list {
    padding: 16px 14px 0;
    gap: 12px;
  }
  .list-controls {
    flex-direction: column;
    align-items: stretch;
  }
  .settings-save {
    gap: 6px;
  }
}
.manager-feedback {
  display: grid;
  gap: 10px;
}
.remember-page-mode {
  display: flex;
  margin-top: 16px;
}
.dialog-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}
.manager-heading {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding-bottom: 8px;
}
.heading-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}
.manager-heading h1 {
  margin: 0;
  font-size: 23px;
  font-weight: 600;
  text-wrap: balance;
}
.manager-heading p {
  margin: 6px 0 0;
  color: var(--mower-text-muted);
  font-variant-numeric: tabular-nums;
}
.section-description {
  margin: 0 0 14px;
  color: var(--mower-text-muted);
}
.global-settings {
  padding: 16px 0;
  border-top: 1px solid var(--mower-divider);
}
.global-settings summary {
  cursor: pointer;
  font-weight: 600;
}
.global-settings[open] summary {
  margin-bottom: 16px;
}
.preview-results > span {
  color: var(--mower-text-muted);
  font-size: 12px;
}
.preview-results {
  box-sizing: border-box;
  width: 100%;
  padding: 12px;
  background: var(--mower-control-surface);
  border-radius: 8px;
  overflow-wrap: anywhere;
}
.preview-results summary {
  cursor: pointer;
  padding: 10px 0;
}
.workspace-toolbar,
.instance-filters,
.selection-toolbar,
.instance-actions {
  display: flex;
  align-items: center;
  gap: 10px;
}
.workspace-toolbar {
  order: 2;
  flex: 1;
  justify-content: flex-end;
}
.instance-search {
  max-width: 290px;
  min-width: 146px;
}
.instance-filters {
  flex-wrap: wrap;
  padding: 4px 0;
}
.filter-count {
  margin-left: 8px;
  opacity: 0.65;
  font-variant-numeric: tabular-nums;
}
.visible-count {
  font-size: 12px;
  color: var(--mower-text-muted);
  margin-left: 6px;
}
.selection-toolbar {
  min-height: 28px;
  flex-wrap: wrap;
  font-size: 12px;
}
.selection-count {
  color: var(--mower-primary-text);
}
.selection-hint {
  font-size: 12px;
  margin-left: auto;
}
.instance-list {
  isolation: isolate;
  margin-bottom: 24px;
  max-height: max(340px, calc(100dvh - 220px));
  border: 1px solid var(--mower-border);
  border-radius: 12px;
  overflow: auto;
  background: var(--mower-surface);
}
.instance-list-header,
.instance-row {
  display: grid;
  grid-template-columns: 24px minmax(130px, 1fr) 80px 110px 294px;
  align-items: center;
  column-gap: 12px;
}
.instance-list-header {
  position: sticky;
  top: 0;
  z-index: 3;
  padding: 12px 18px;
  font-size: 12px;
  color: var(--mower-text-muted);
  background: var(--mower-surface);
  border-bottom: 1px solid var(--mower-border);
}
.instance-row {
  position: relative;
  z-index: 0;
  padding: 12px 18px;
  border-top: 1px solid var(--mower-divider);
}
.instance-row:first-of-type {
  border-top: none;
}
.instance-row:hover {
  background: var(--mower-control-hover);
}
.instance-row-selected {
  background: var(--mower-primary-block);
}
.instance-identity,
.instance-meta {
  display: grid;
  gap: 5px;
  min-width: 0;
}
.instance-name {
  font-size: 14px;
  overflow-wrap: anywhere;
}
.relay-notice {
  font-size: 12px;
  overflow-wrap: anywhere;
}
.folder-content {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--mower-text-muted);
  font-size: 12px;
}
.instance-meta {
  font-size: 12px;
  color: var(--mower-text-muted);
  font-variant-numeric: tabular-nums;
}
.instance-actions {
  display: grid;
  grid-template-columns: 76px 68px 96px 30px;
  justify-content: end;
  gap: 6px;
}
.actions-column {
  min-width: 286px;
  text-align: right;
}
.instance-empty {
  padding: 64px 16px;
  border: 1px dashed var(--mower-border);
  border-radius: 12px;
}
@media (max-width: 1040px) {
  .instance-list {
    max-height: max(300px, calc(100dvh - 270px));
  }
}
@media (max-width: 910px) {
  .visible-count {
    display: none;
  }
}
@media (max-width: 800px) {
  .instance-list {
    max-height: none;
  }
  .instance-list-header {
    display: none;
  }
  .instance-row {
    grid-template-columns: 24px minmax(0, 1fr) auto;
    gap: 12px;
  }
  .instance-meta {
    grid-column: 2;
    display: flex;
    flex-wrap: wrap;
    gap: 12px;
  }
  .instance-actions {
    grid-column: 2 / -1;
    justify-content: start;
  }
}
@media (max-width: 750px) {
  .instance-search {
    max-width: none;
  }
  .selection-hint {
    display: none;
  }
  .workspace-toolbar {
    order: 0;
  }
  .instance-filters {
    gap: 2px;
  }
  .instance-actions {
    grid-column: 1 / -1;
    grid-template-columns: repeat(2, minmax(0, 1fr)) minmax(85px, 1.2fr) 32px;
  }
  .instance-row {
    padding: 14px;
    row-gap: 6px;
  }
  .manager-heading {
    gap: 6px;
  }
  .manager-heading h1 {
    font-size: 20px;
  }
  .manager-heading p {
    font-size: 12px;
  }
}
@media (max-width: 410px) {
  .filter-count {
    margin-left: 3px;
  }
  .instance-filters :deep(.n-button) {
    padding-inline: 6px;
  }
  .instance-actions {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .settings-save {
    flex-wrap: wrap;
  }
  .batch-change-count {
    width: 100%;
  }
}
.reason {
  margin-top: 8px;
  color: var(--mower-warning-text);
  font-size: 12px;
  overflow-wrap: anywhere;
}
.delete-notice {
  overflow-wrap: anywhere;
}
.ai-risk-content {
  max-height: min(320px, calc(100dvh - 240px));
  overflow-y: auto;
  overflow-wrap: anywhere;
}
.ai-risk-notice p:first-child {
  margin-top: 0;
}
.ai-risk-notice p:last-child {
  margin-bottom: 0;
}
.batch-change-count {
  margin-right: auto;
  font-size: 13px;
  color: inherit;
  opacity: 0.65;
}
.batch-table-scroll {
  isolation: isolate;
  max-height: max(300px, calc(100dvh - 300px));
  border-radius: 12px;
  overflow: auto;
  border: 1px solid var(--mower-border);
}
.settings-content {
  max-height: calc(100dvh - 190px);
  overflow-y: auto;
}
.dialog-error {
  margin-bottom: 12px;
}
.batch-table {
  width: 100%;
  min-width: 848px;
  table-layout: fixed;
  border-spacing: 0;
  font-size: 13px;
}
.batch-name-col {
  width: 142px;
}
.batch-token-col {
  width: 160px;
}
.batch-port-col {
  width: 136px;
}
.batch-ai-col,
.batch-autostart-col {
  width: 142px;
}
.batch-updates-col {
  width: 126px;
}
.batch-table th,
.batch-table td {
  padding: 10px;
  text-align: left;
  border-bottom: 1px solid var(--mower-border);
  background: var(--mower-surface);
}
.batch-table td {
  position: relative;
  z-index: 0;
}
.batch-table thead th {
  position: sticky;
  top: 0;
  z-index: 2;
  background: var(--mower-surface);
  font-weight: 500;
  white-space: nowrap;
}
.batch-table thead :deep(.n-checkbox__label) {
  white-space: nowrap;
}
.batch-table th:first-child {
  position: sticky;
  left: 0;
  z-index: 1;
  border-right: 1px solid var(--mower-border);
}
.batch-table thead th:first-child {
  z-index: 3;
}
.batch-instance-name {
  display: block;
  overflow-wrap: anywhere;
  margin-bottom: 6px;
  font-weight: 500;
}
.batch-results {
  max-height: 240px;
  overflow-y: auto;
  overflow-wrap: anywhere;
  padding-left: 20px;
  margin: 0;
}
.dialog-actions {
  justify-content: flex-end;
}
</style>
