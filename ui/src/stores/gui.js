import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import axios from 'axios'
import { DEFAULT_RUNNING_LOG_LAYOUT, isValidRunningLogLayout } from '@/utils/logLayoutConfig'

const appearanceUrl = `${import.meta.env.VITE_HTTP_URL || ''}/gui/appearance`
const validDisplay = (value) => value === 'version' || value === 'channel'
const validLanguage = (value) => value === 'zh' || value === 'en'
const validLayout = (value) => value === 'checklist' || value === 'waterfall'
const validTaskQueueDisplay = (value) => value === 'portraits' || value === 'names'
const validReportMode = (value) => value === 'standard' || value === 'stock'
const validDecorationMode = (value) => value === 'auto' || value === 'on' || value === 'off'
const validConfigurationLayout = (value) => value === 'separate' || value === 'combined'
const validIdList = (value) =>
  Array.isArray(value) &&
  value.every((id) => typeof id === 'string' && id) &&
  new Set(value).size === value.length
// 任务配置和设置右侧导航的顺序：分组和条目两个标识列表，都为空时按默认顺序排列。
const validNavigationOrder = (value) =>
  Boolean(value) &&
  typeof value === 'object' &&
  !Array.isArray(value) &&
  validIdList(value.groups ?? []) &&
  validIdList(value.entries ?? [])
const emptyNavigationOrder = () => ({ groups: [], entries: [] })
// 右侧导航的宽度（CSS 像素），任务配置和设置共用；null 时按页面默认宽度显示。
const validNavigationWidth = (value) =>
  value === null || (Number.isInteger(value) && value >= 160 && value <= 640)
const navigationOrderKeys = {
  tasks: 'task_navigation_order',
  settings: 'settings_navigation_order'
}

function normalizedOrder(value) {
  return validNavigationOrder(value)
    ? { groups: [...(value.groups ?? [])], entries: [...(value.entries ?? [])] }
    : emptyNavigationOrder()
}

function decorationPreference(key, label) {
  return { key, label, mode: ref('auto'), saving: ref(false), error: ref(''), failed: null }
}

export const useGuiStore = defineStore('gui', () => {
  const softwareVersionDisplay = ref('version')
  const softwareVersionLanguage = ref('en')
  // 旧版全部设置的显示方式；保留读写以兼容已保存的偏好，页面不再使用。
  const taskSettingsLayout = ref('checklist')
  const taskQueueDisplay = ref('portraits')
  const runningLogLayout = ref(DEFAULT_RUNNING_LOG_LAYOUT)
  const runningLogLayoutDialogOpen = ref(false)

  function openRunningLogLayoutDialog() {
    runningLogLayoutDialogOpen.value = true
  }

  function closeRunningLogLayoutDialog() {
    runningLogLayoutDialogOpen.value = false
  }
  const watermarkVisible = ref(true)
  const baseReportMode = ref('standard')
  const halloween = decorationPreference('halloween_mode', '万圣节装饰')
  const christmas = decorationPreference('christmas_mode', '圣诞节装饰')
  // 任务配置与设置分成两页（separate），或连成一页、从任务一直滑到设置（combined）。
  const configurationLayout = ref('separate')
  const taskNavigationOrder = ref(emptyNavigationOrder())
  const settingsNavigationOrder = ref(emptyNavigationOrder())
  const configurationNavigationWidth = ref(null)
  const loaded = ref(false)
  const loading = ref(false)
  const saving = ref(false)
  const layoutSaving = ref(false)
  const taskQueueDisplaySaving = ref(false)
  const runningLogLayoutSaving = ref(false)
  const watermarkSaving = ref(false)
  const reportModeSaving = ref(false)
  const configurationLayoutSaving = ref(false)
  const navigationOrderSaving = ref(false)
  const error = ref('')
  const layoutError = ref('')
  const taskQueueDisplayError = ref('')
  const runningLogLayoutError = ref('')
  const watermarkError = ref('')
  const reportModeError = ref('')
  const configurationLayoutError = ref('')
  const navigationOrderError = ref('')
  const displayDisabled = computed(
    () =>
      !loaded.value ||
      loading.value ||
      saving.value ||
      layoutSaving.value ||
      taskQueueDisplaySaving.value ||
      runningLogLayoutSaving.value ||
      watermarkSaving.value ||
      reportModeSaving.value ||
      halloween.saving.value ||
      christmas.saving.value ||
      configurationLayoutSaving.value ||
      navigationOrderSaving.value
  )
  const layoutDisabled = displayDisabled
  const runningLogLayoutDisabled = displayDisabled
  const watermarkDisabled = displayDisabled
  const reportModeDisabled = displayDisabled
  let loadRequest = null
  let failedDisplay = null
  let failedLanguage = null
  let failedLayout = null
  let failedTaskQueueDisplay = null
  let failedWatermark = null
  let failedReportMode = null
  let failedConfigurationLayout = null
  let navigationWidthSave = Promise.resolve(false)

  async function load() {
    if (loadRequest) return loadRequest
    if (loaded.value) return true
    loading.value = true
    error.value = ''
    layoutError.value = ''
    taskQueueDisplayError.value = ''
    runningLogLayoutError.value = ''
    watermarkError.value = ''
    reportModeError.value = ''
    halloween.error.value = ''
    christmas.error.value = ''
    configurationLayoutError.value = ''
    navigationOrderError.value = ''
    loadRequest = (async () => {
      try {
        const { data } = await axios.get(appearanceUrl, { timeout: 5000 })
        if (!validDisplay(data?.software_version_display)) throw new Error()
        if (
          data.software_version_language !== undefined &&
          !validLanguage(data.software_version_language)
        )
          throw new Error()
        if (data.task_settings_layout !== undefined && !validLayout(data.task_settings_layout))
          throw new Error()
        if (
          data.task_queue_display !== undefined &&
          !validTaskQueueDisplay(data.task_queue_display)
        )
          throw new Error()
        if (data.watermark_visible !== undefined && typeof data.watermark_visible !== 'boolean')
          throw new Error()
        if (data.base_report_mode !== undefined && !validReportMode(data.base_report_mode))
          throw new Error()
        for (const { key } of [halloween, christmas]) {
          if (data[key] !== undefined && !validDecorationMode(data[key])) throw new Error()
        }
        if (
          data.configuration_layout !== undefined &&
          !validConfigurationLayout(data.configuration_layout)
        )
          throw new Error()
        for (const key of Object.values(navigationOrderKeys)) {
          if (data[key] !== undefined && !validNavigationOrder(data[key])) throw new Error()
        }
        if (
          data.configuration_navigation_width !== undefined &&
          !validNavigationWidth(data.configuration_navigation_width)
        )
          throw new Error()
        softwareVersionDisplay.value = data.software_version_display
        softwareVersionLanguage.value = data.software_version_language ?? 'en'
        taskSettingsLayout.value = data.task_settings_layout ?? 'checklist'
        taskQueueDisplay.value = data.task_queue_display ?? 'portraits'
        runningLogLayout.value = isValidRunningLogLayout(data.running_log_layout)
          ? data.running_log_layout
          : DEFAULT_RUNNING_LOG_LAYOUT
        watermarkVisible.value = data.watermark_visible ?? true
        baseReportMode.value = data.base_report_mode ?? 'standard'
        halloween.mode.value = data.halloween_mode ?? 'auto'
        christmas.mode.value = data.christmas_mode ?? 'auto'
        configurationLayout.value = data.configuration_layout ?? 'separate'
        taskNavigationOrder.value = normalizedOrder(data.task_navigation_order)
        settingsNavigationOrder.value = normalizedOrder(data.settings_navigation_order)
        configurationNavigationWidth.value = data.configuration_navigation_width ?? null
        loaded.value = true
        return true
      } catch {
        error.value = '软件版本显示偏好读取失败，请重试。'
        layoutError.value = '全部设置显示偏好读取失败，请重试。'
        taskQueueDisplayError.value = '任务列表显示方式读取失败，请重试。'
        runningLogLayoutError.value = '运行日志布局偏好读取失败，请重试。'
        watermarkError.value = '版本水印设置读取失败，请重试。'
        reportModeError.value = '基建报表显示偏好读取失败，请重试。'
        halloween.error.value = '万圣节装饰设置读取失败，请重试。'
        christmas.error.value = '圣诞节装饰设置读取失败，请重试。'
        configurationLayoutError.value = '任务配置与设置的排列方式读取失败，请重试。'
        navigationOrderError.value = '导航顺序读取失败，请重试。'
        return false
      } finally {
        loading.value = false
      }
    })().finally(() => {
      loadRequest = null
    })
    return loadRequest
  }

  async function setSoftwareVersionDisplay(value) {
    if (displayDisabled.value || !validDisplay(value)) return false
    if (value === softwareVersionDisplay.value) return true
    const previous = softwareVersionDisplay.value
    softwareVersionDisplay.value = value
    saving.value = true
    error.value = ''
    failedDisplay = null
    failedLanguage = null
    try {
      const { data } = await axios.put(
        appearanceUrl,
        { software_version_display: value },
        { timeout: 5000 }
      )
      if (data?.software_version_display !== value) throw new Error()
      return true
    } catch {
      softwareVersionDisplay.value = previous
      failedDisplay = value
      error.value = '软件版本显示偏好保存失败，已恢复原来的显示。请重试。'
      return false
    } finally {
      saving.value = false
    }
  }

  function retry() {
    if (!loaded.value) return load()
    return failedLanguage === null
      ? setSoftwareVersionDisplay(failedDisplay)
      : setSoftwareVersionLanguage(failedLanguage)
  }

  async function setSoftwareVersionLanguage(value) {
    if (displayDisabled.value || !validLanguage(value)) return false
    if (value === softwareVersionLanguage.value) return true
    const previous = softwareVersionLanguage.value
    softwareVersionLanguage.value = value
    saving.value = true
    error.value = ''
    failedDisplay = null
    failedLanguage = null
    try {
      const { data } = await axios.put(
        appearanceUrl,
        { software_version_language: value },
        { timeout: 5000 }
      )
      if (data?.software_version_language !== value) throw new Error()
      return true
    } catch {
      softwareVersionLanguage.value = previous
      failedLanguage = value
      error.value = '软件版本类型语言保存失败，已恢复原来的显示。请重试。'
      return false
    } finally {
      saving.value = false
    }
  }

  async function setTaskSettingsLayout(value) {
    if (layoutDisabled.value || !validLayout(value)) return false
    if (value === taskSettingsLayout.value) return true
    const previous = taskSettingsLayout.value
    taskSettingsLayout.value = value
    layoutSaving.value = true
    layoutError.value = ''
    failedLayout = null
    try {
      const { data } = await axios.put(
        appearanceUrl,
        { task_settings_layout: value },
        { timeout: 5000 }
      )
      if (data?.task_settings_layout !== value) throw new Error()
      return true
    } catch {
      taskSettingsLayout.value = previous
      failedLayout = value
      layoutError.value = '全部设置显示偏好保存失败，已恢复原来的显示。请重试。'
      return false
    } finally {
      layoutSaving.value = false
    }
  }

  function retryTaskSettingsLayout() {
    return loaded.value ? setTaskSettingsLayout(failedLayout) : load()
  }

  async function setTaskQueueDisplay(value) {
    if (displayDisabled.value || !validTaskQueueDisplay(value)) return false
    if (value === taskQueueDisplay.value) return true
    const previous = taskQueueDisplay.value
    taskQueueDisplay.value = value
    taskQueueDisplaySaving.value = true
    taskQueueDisplayError.value = ''
    failedTaskQueueDisplay = null
    try {
      const { data } = await axios.put(
        appearanceUrl,
        { task_queue_display: value },
        { timeout: 5000 }
      )
      if (data?.task_queue_display !== value) throw new Error()
      return true
    } catch {
      taskQueueDisplay.value = previous
      failedTaskQueueDisplay = value
      taskQueueDisplayError.value = '任务列表显示方式保存失败，已恢复原来的显示。请重试。'
      return false
    } finally {
      taskQueueDisplaySaving.value = false
    }
  }

  function retryTaskQueueDisplay() {
    return loaded.value ? setTaskQueueDisplay(failedTaskQueueDisplay) : load()
  }

  async function setRunningLogLayout(value) {
    if (runningLogLayoutDisabled.value || !isValidRunningLogLayout(value)) return false
    if (value === runningLogLayout.value) return true
    runningLogLayoutSaving.value = true
    runningLogLayoutError.value = ''
    try {
      const { data } = await axios.put(
        appearanceUrl,
        { running_log_layout: value },
        { timeout: 5000 }
      )
      if (data?.running_log_layout !== value) throw new Error()
      runningLogLayout.value = value
      return true
    } catch {
      runningLogLayoutError.value = '布局保存失败。可以再次点击「保存布局」重试。'
      return false
    } finally {
      runningLogLayoutSaving.value = false
    }
  }

  async function setBaseReportMode(value) {
    if (reportModeDisabled.value || !validReportMode(value)) return false
    if (value === baseReportMode.value) return true
    const previous = baseReportMode.value
    baseReportMode.value = value
    reportModeSaving.value = true
    reportModeError.value = ''
    failedReportMode = null
    try {
      const { data } = await axios.put(
        appearanceUrl,
        { base_report_mode: value },
        { timeout: 5000 }
      )
      if (data?.base_report_mode !== value) throw new Error()
      return true
    } catch {
      baseReportMode.value = previous
      failedReportMode = value
      reportModeError.value = '基建报表显示偏好保存失败，已恢复原来的显示。请重试。'
      return false
    } finally {
      reportModeSaving.value = false
    }
  }

  function retryReportMode() {
    return loaded.value ? setBaseReportMode(failedReportMode) : load()
  }

  async function setDecorationMode(target, other, value) {
    if (displayDisabled.value || !validDecorationMode(value)) return false
    if (value === target.mode.value) return true
    const previous = target.mode.value
    const previousOther = other.mode.value
    // 只提交当前选择，避免把另一页面刚关闭的节日改回自动。
    if (value === 'on' && previousOther === 'on') other.mode.value = 'auto'
    target.mode.value = value
    target.saving.value = true
    target.error.value = ''
    target.failed = null
    try {
      const { data } = await axios.put(appearanceUrl, { [target.key]: value }, { timeout: 5000 })
      const savedOther = data?.[other.key] === undefined ? previousOther : data[other.key]
      if (data?.[target.key] !== value || !validDecorationMode(savedOther)) throw new Error()
      if (value === 'on' && savedOther === 'on') throw new Error()
      if (savedOther !== previousOther) {
        other.mode.value = savedOther
        other.error.value = ''
        other.failed = null
      }
      return true
    } catch {
      target.mode.value = previous
      other.mode.value = previousOther
      target.failed = value
      target.error.value = `${target.label}设置保存失败，已恢复原来的显示。请重试。`
      return false
    } finally {
      target.saving.value = false
    }
  }

  const setHalloweenMode = (value) => setDecorationMode(halloween, christmas, value)
  const setChristmasMode = (value) => setDecorationMode(christmas, halloween, value)

  async function setConfigurationLayout(value) {
    if (displayDisabled.value || !validConfigurationLayout(value)) return false
    if (value === configurationLayout.value) return true
    const previous = configurationLayout.value
    configurationLayout.value = value
    configurationLayoutSaving.value = true
    configurationLayoutError.value = ''
    failedConfigurationLayout = null
    try {
      const { data } = await axios.put(
        appearanceUrl,
        { configuration_layout: value },
        { timeout: 5000 }
      )
      if (data?.configuration_layout !== value) throw new Error()
      return true
    } catch {
      configurationLayout.value = previous
      failedConfigurationLayout = value
      configurationLayoutError.value =
        '任务配置与设置的排列方式保存失败，已恢复原来的排列。请重试。'
      return false
    } finally {
      configurationLayoutSaving.value = false
    }
  }

  function retryConfigurationLayout() {
    return loaded.value ? setConfigurationLayout(failedConfigurationLayout) : load()
  }

  // 拖动导航边缘时只改变显示的宽度，松开后再保存。
  function previewConfigurationNavigationWidth(width) {
    if (validNavigationWidth(width)) configurationNavigationWidth.value = width
  }

  // 保存导航宽度；与运行日志的栏宽一样，保存失败时保留当前显示，下次打开时按已保存的宽度显示。
  async function setConfigurationNavigationWidth(width) {
    if (!validNavigationWidth(width)) return false
    configurationNavigationWidth.value = width
    if (!loaded.value) return false
    const save = navigationWidthSave.then(async () => {
      if (navigationWidthSave !== save) return false
      try {
        const { data } = await axios.put(
          appearanceUrl,
          { configuration_navigation_width: width },
          { timeout: 5000 }
        )
        return data?.configuration_navigation_width === width
      } catch {
        return false
      }
    })
    navigationWidthSave = save
    return save
  }

  // 保存右侧导航的顺序（kind 为 tasks 或 settings）。保存成功后页面和导航才换成新顺序；
  // 失败时保留原来的顺序，调整顺序的窗口显示错误并可以再次保存。
  async function setNavigationOrder(kind, order) {
    const key = navigationOrderKeys[kind]
    if (!key || displayDisabled.value || !validNavigationOrder(order)) return false
    const value = normalizedOrder(order)
    navigationOrderSaving.value = true
    navigationOrderError.value = ''
    try {
      const { data } = await axios.put(appearanceUrl, { [key]: value }, { timeout: 5000 })
      if (JSON.stringify(normalizedOrder(data?.[key])) !== JSON.stringify(value)) throw new Error()
      ;(kind === 'tasks' ? taskNavigationOrder : settingsNavigationOrder).value = value
      return true
    } catch {
      navigationOrderError.value = '顺序保存失败，原来的顺序没有改变。请重试。'
      return false
    } finally {
      navigationOrderSaving.value = false
    }
  }

  async function setWatermarkVisible(value, confirmation = '') {
    if (watermarkDisabled.value || typeof value !== 'boolean') return false
    if (value === watermarkVisible.value) return true
    if (!value && confirmation !== '反馈问题时务必说明具体版本') return false
    const previous = watermarkVisible.value
    watermarkVisible.value = value
    watermarkSaving.value = true
    watermarkError.value = ''
    failedWatermark = null
    const payload = { watermark_visible: value }
    if (!value) payload.watermark_confirmation = confirmation
    try {
      const { data } = await axios.put(appearanceUrl, payload, { timeout: 5000 })
      if (data?.watermark_visible !== value) throw new Error()
      return true
    } catch {
      watermarkVisible.value = previous
      failedWatermark = { value, confirmation }
      watermarkError.value = '版本水印设置保存失败，已恢复原来的显示。请重试。'
      return false
    } finally {
      watermarkSaving.value = false
    }
  }

  function retryWatermarkVisible() {
    if (!loaded.value) return load()
    return failedWatermark
      ? setWatermarkVisible(failedWatermark.value, failedWatermark.confirmation)
      : false
  }

  return {
    softwareVersionDisplay,
    softwareVersionLanguage,
    taskSettingsLayout,
    taskQueueDisplay,
    runningLogLayout,
    runningLogLayoutDialogOpen,
    openRunningLogLayoutDialog,
    closeRunningLogLayoutDialog,
    watermarkVisible,
    baseReportMode,
    halloweenMode: halloween.mode,
    christmasMode: christmas.mode,
    configurationLayout,
    taskNavigationOrder,
    settingsNavigationOrder,
    configurationNavigationWidth,
    loaded,
    loading,
    saving,
    layoutSaving,
    taskQueueDisplaySaving,
    runningLogLayoutSaving,
    watermarkSaving,
    reportModeSaving,
    halloweenSaving: halloween.saving,
    christmasSaving: christmas.saving,
    configurationLayoutSaving,
    navigationOrderSaving,
    error,
    layoutError,
    taskQueueDisplayError,
    runningLogLayoutError,
    watermarkError,
    reportModeError,
    halloweenError: halloween.error,
    christmasError: christmas.error,
    configurationLayoutError,
    navigationOrderError,
    displayDisabled,
    layoutDisabled,
    runningLogLayoutDisabled,
    watermarkDisabled,
    reportModeDisabled,
    halloweenDisabled: displayDisabled,
    christmasDisabled: displayDisabled,
    load,
    setSoftwareVersionDisplay,
    setSoftwareVersionLanguage,
    setTaskSettingsLayout,
    setTaskQueueDisplay,
    setRunningLogLayout,
    setBaseReportMode,
    setHalloweenMode,
    setChristmasMode,
    setWatermarkVisible,
    setConfigurationLayout,
    setNavigationOrder,
    previewConfigurationNavigationWidth,
    setConfigurationNavigationWidth,
    retry,
    retryTaskSettingsLayout,
    retryTaskQueueDisplay,
    retryReportMode,
    retryHalloweenMode: () => (loaded.value ? setHalloweenMode(halloween.failed) : load()),
    retryChristmasMode: () => (loaded.value ? setChristmasMode(christmas.failed) : load()),
    retryWatermarkVisible,
    retryConfigurationLayout
  }
})
