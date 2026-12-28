<script setup>
import { tipProps } from '@/utils/hoverTips'
import { computed, defineComponent, h, inject, onMounted, onUnmounted, ref, watch } from 'vue'
import { useThemeVars } from 'naive-ui'
import { routeLocationKey } from 'vue-router'
import LoadingSkeleton from '@/components/LoadingSkeleton.vue'
import ScreenshotPreviewImage from '@/components/ScreenshotPreviewImage.vue'
import { createSkeletonShape, skeletonCount } from '@/utils/skeletonShape'

// 读取时骨架各行正文的宽度（百分比）依次取用；行数按上次读到的条数（列表可见部分为止），上次没有记录时不画行。
const SKELETON_WIDTHS = [72, 54, 86, 62, 78, 46, 68, 58]
const SKELETON_LIMIT = { events: 8, logs: 14 }
const axios = inject('axios')
const route = inject(routeLocationKey, null)
const themeVars = useThemeVars()
const deleteDialogStyle = computed(() => ({
  width: 'min(440px, calc(100vw - 32px))',
  '--mower-control-surface': themeVars.value.actionColor,
  '--mower-error': themeVars.value.errorColor
}))
const queryAt = ref(Date.now())
const loadedAt = ref(queryAt.value)
const timeCenter = ref(queryAt.value)
const browseMode = ref('time')
const truncated = ref(false)
const events = ref([])
const logs = ref([])
const eventLoading = ref(false)
const logLoading = ref(false)
// 打开页面就会读取异常记录和日志：第一次读取开始之前也画占位，第一帧不会先闪出“没有日志”。
const eventsRequested = ref(false)
const logsRequested = ref(false)
const eventsLoaded = ref(false)
const windowLoaded = ref(false)
const eventsBusy = computed(
  () => !eventsLoaded.value && (eventLoading.value || !eventsRequested.value)
)
const logsBusy = computed(() => !windowLoaded.value && (logLoading.value || !logsRequested.value))
const eventError = ref('')
const logError = ref('')
const activeEventId = ref('')
const screenshots = ref([])
const imageIndex = ref(0)
const imageFailed = ref(false)
const imageUrl = ref('')
const shotImage = ref(null)

function openImagePreview() {
  shotImage.value?.showPreview()
}
const searchText = ref('')
const levelFilter = ref('all')
const exporting = ref(false)
const exportError = ref('')
const selectedEventIds = ref([])
const pendingDeleteEvents = ref(null)
const showExportDialog = ref(false)
const exportCenter = ref(null)
const exportRange = ref(null)
const includeScreenshots = ref(true)
const deleting = ref(false)
const deleteError = ref('')
const analysisLoading = ref(false)
const analysisText = ref('')
const analysisError = ref('')
let requestVersion = 0
let eventRequestVersion = 0

const levelOptions = [
  { label: '全部级别', value: 'all' },
  { label: '错误', value: 'ERROR' },
  { label: '严重错误', value: 'CRITICAL' },
  { label: '警告', value: 'WARNING' },
  { label: '信息', value: 'INFO' },
  { label: '调试', value: 'DEBUG' }
]

const selectedEvents = computed(() =>
  events.value.filter((event) => selectedEventIds.value.includes(event.id))
)
const allEventsSelected = computed(
  () => events.value.length > 0 && selectedEvents.value.length === events.value.length
)
const archiveBusy = computed(() => deleting.value || exporting.value)

const activeEvent = computed(() => events.value.find((event) => event.id === activeEventId.value))
const imagePath = computed(() => screenshots.value[imageIndex.value] || '')
const historyAt = computed(() => {
  const at = route?.query?.at
  if (typeof at !== 'string' || !at || /\D/.test(at)) return null
  const timestamp = Number(at)
  return Number.isSafeInteger(timestamp) && timestamp <= Date.now() + 3600000 ? timestamp : null
})
const imageCaption = computed(() => {
  if (!imagePath.value) return '当前窗口没有可读取的截图'
  const time = imageTime(imagePath.value)
  return browseMode.value === 'time' &&
    loadedAt.value === historyAt.value &&
    imageIndex.value === imageNearest(loadedAt.value)
    ? `所选时间附近的截图 · ${time}`
    : time
})
const canExport = computed(
  () => !logLoading.value && !logError.value && (browseMode.value === 'time' || !!activeEvent.value)
)
const exportRangeError = computed(() => {
  const [start, end] = exportRange.value || []
  if (!Number.isFinite(start) || !Number.isFinite(end) || start < 0 || start >= end) {
    return '请选择有效的导出起止时间'
  }
  if (end - start > 7 * 86400000) return '单次最多导出 7 天，请缩小范围'
  if (end > Date.now() + 3600000) return '结束时间不能超过当前时间一小时'
  return ''
})
const windowLabel = computed(() => {
  const first = activeEvent.value ? Number(activeEvent.value.time_ns) / 1e6 : loadedAt.value
  const last = activeEvent.value
    ? Number(activeEvent.value.last_error_ns || activeEvent.value.time_ns) / 1e6
    : first
  const format = (value) => new Date(value).toLocaleString('zh-CN', { hour12: false })
  return `${format(first - 300000)} — ${format(last + 300000)}`
})
const shapeCache = createSkeletonShape('log-schedule', {
  events: skeletonCount(SKELETON_LIMIT.events, 4),
  logs: skeletonCount(SKELETON_LIMIT.logs, 8),
  screenshots: true
})
const skeletonShape = ref(shapeCache.read())
const screenshotSkeleton = computed(() => logsBusy.value && skeletonShape.value.screenshots)
const skeletonRows = (key) =>
  Array.from(
    { length: skeletonShape.value[key] },
    (_, index) => SKELETON_WIDTHS[index % SKELETON_WIDTHS.length]
  )
function rememberSkeletonShape(changes) {
  skeletonShape.value = { ...skeletonShape.value, ...changes }
  shapeCache.save(skeletonShape.value)
}

// 在各自的渲染函数里读取插槽，避免切换截图时重新生成归档和日志的所有行。
const PanelList = defineComponent({
  props: { timeZone: String },
  setup(_, { slots }) {
    return () => h('div', slots.default())
  }
})

// 归档时间按本地时区显示。系统时区变化后，在下次页面更新时刷新归档时间。
function localTimeZone() {
  return Intl.DateTimeFormat().resolvedOptions().timeZone
}

const parsedLogs = computed(() =>
  logs.value.map((row, index) => ({ ...row, index, ...parseLog(row.message) }))
)
const visibleLogs = computed(() => {
  const search = searchText.value.trim().toLocaleLowerCase()
  const level = levelFilter.value
  if (level === 'all' && !search) return parsedLogs.value
  return parsedLogs.value.filter(
    (row) =>
      (level === 'all' || row.level === level) &&
      (!search || row.message.toLocaleLowerCase().includes(search))
  )
})

function parseLog(message) {
  const firstLine = message.split('\n', 1)[0]
  const match = firstLine.match(
    /^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(?:,\d+)? .*? (DEBUG|INFO|WARNING|ERROR|CRITICAL) [^:]*: (.*)$/
  )
  if (!match) {
    return { level: 'INFO', summary: firstLine, detail: message.slice(firstLine.length).trim() }
  }
  return {
    level: match[1],
    summary: match[2],
    detail: message.slice(firstLine.length).trim()
  }
}

function formatTime(timestampNs) {
  return new Date(Number(timestampNs) / 1000000).toLocaleString('zh-CN', { hour12: false })
}

function imageTime(path) {
  const stem =
    path
      .split('/')
      .at(-1)
      ?.replace(/\.(jpg|png)$/, '') || ''
  return /^\d{18,}$/.test(stem) ? formatTime(stem) : stem
}

function imageNearest(center) {
  let best = 0
  let distance = Infinity
  for (let index = 0; index < screenshots.value.length; index++) {
    const timestamp =
      Number(
        screenshots.value[index]
          .split('/')
          .at(-1)
          .replace(/\.(jpg|png)$/, '')
      ) / 1e6
    const nextDistance = Math.abs(timestamp - center)
    if (nextDistance < distance) {
      best = index
      distance = nextDistance
    }
  }
  return best
}

async function loadEvents() {
  if (archiveBusy.value) return
  const version = ++eventRequestVersion
  eventLoading.value = true
  eventsRequested.value = true
  eventError.value = ''
  try {
    const response = await axios.get(`${import.meta.env.VITE_HTTP_URL}/diagnostics/errors`)
    if (version !== eventRequestVersion) return
    events.value = response.data.events || []
    eventsLoaded.value = true
    rememberSkeletonShape({ events: Math.min(events.value.length, SKELETON_LIMIT.events) })
    selectedEventIds.value = selectedEvents.value.map((event) => event.id)
    if (browseMode.value === 'archives') {
      if (events.value.length) selectEvent(activeEvent.value || events.value[0])
      else {
        ++requestVersion
        activeEventId.value = ''
        logLoading.value = false
        clearEvidence()
      }
    }
  } catch {
    if (version === eventRequestVersion) eventError.value = '异常记录读取失败'
  } finally {
    if (version === eventRequestVersion) eventLoading.value = false
  }
}

function clearEvidence() {
  windowLoaded.value = false
  showExportDialog.value = false
  logs.value = []
  screenshots.value = []
  imageIndex.value = 0
  imageFailed.value = false
  truncated.value = false
  logError.value = ''
  exportError.value = ''
  analysisText.value = ''
  analysisError.value = ''
}

async function loadLogs(center, event = null) {
  const version = ++requestVersion
  if (loadedAt.value !== center || activeEventId.value !== (event?.id || '')) clearEvidence()
  logError.value = ''
  activeEventId.value = event?.id || ''
  loadedAt.value = center
  logLoading.value = true
  logsRequested.value = true
  const path = event ? `/diagnostics/errors/${event.id}/logs` : '/diagnostics/timeline'
  try {
    const response = await axios.get(`${import.meta.env.VITE_HTTP_URL}${path}`, {
      params: event ? undefined : { at: center }
    })
    if (version !== requestVersion) return
    logs.value = response.data.logs || []
    screenshots.value = event
      ? [...(event.screenshots || [])]
      : response.data.screenshots || [
          ...new Set(logs.value.map((row) => row.screenshot).filter(Boolean))
        ]
    imageIndex.value = imageNearest(center)
    truncated.value = !!response.data.truncated
    windowLoaded.value = true
    rememberSkeletonShape({
      logs: Math.min(logs.value.length, SKELETON_LIMIT.logs),
      screenshots: screenshots.value.length > 0
    })
  } catch {
    if (version === requestVersion) logError.value = '日志读取失败，请点击刷新重试'
  } finally {
    if (version === requestVersion) logLoading.value = false
  }
}

function loadWindow(center = queryAt.value) {
  if (!Number.isFinite(center)) return
  browseMode.value = 'time'
  queryAt.value = center
  timeCenter.value = center
  return loadLogs(center)
}

function selectEvent(event) {
  browseMode.value = 'archives'
  return loadLogs(Math.floor(event.time_ns / 1e6), event)
}

function setBrowseMode(mode) {
  if (mode === browseMode.value) return
  if (mode === 'time') return loadWindow(timeCenter.value)
  browseMode.value = 'archives'
  if (events.value.length) return selectEvent(events.value[0])
  ++requestVersion
  activeEventId.value = ''
  logLoading.value = false
  clearEvidence()
}

function moveWindow(step) {
  return loadWindow(Math.max(0, Math.min(Date.now(), loadedAt.value + step * 600000)))
}

function refreshLogs() {
  if (browseMode.value === 'archives' && !activeEvent.value) return
  return activeEvent.value ? selectEvent(activeEvent.value) : loadWindow(loadedAt.value)
}

function onTabKeydown(event) {
  if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return
  event.preventDefault()
  const mode =
    event.key === 'Home'
      ? 'time'
      : event.key === 'End'
        ? 'archives'
        : browseMode.value === 'time'
          ? 'archives'
          : 'time'
  setBrowseMode(mode)
  event.currentTarget.parentElement
    .querySelector(`#${mode === 'time' ? 'time' : 'archives'}-tab`)
    .focus()
}

function showScreenshot(path) {
  let index = screenshots.value.indexOf(path)
  if (index < 0) {
    screenshots.value.push(path)
    index = screenshots.value.length - 1
  }
  imageIndex.value = index
  imageFailed.value = false
}

function moveImage(step) {
  imageIndex.value = Math.max(0, Math.min(screenshots.value.length - 1, imageIndex.value + step))
  imageFailed.value = false
}

function onImageSeek() {
  imageFailed.value = false
}

function jumpToNow() {
  return loadWindow(Date.now())
}

function setExportHours(hours) {
  exportRange.value = [
    Math.max(0, exportCenter.value - hours * 3600000),
    exportCenter.value + 300000
  ]
}

function beginExport(withScreenshots = true) {
  if (!canExport.value || exporting.value) return
  includeScreenshots.value = withScreenshots
  if (activeEvent.value) return exportWindow()
  exportCenter.value = loadedAt.value
  setExportHours(1)
  exportError.value = ''
  showExportDialog.value = true
}

async function exportWindow() {
  if (!canExport.value || exporting.value) return
  const event = activeEvent.value
  if (!event && (!showExportDialog.value || exportRangeError.value)) return
  exporting.value = true
  exportError.value = ''
  const center = event ? Math.floor(event.time_ns / 1000000) : exportCenter.value
  const path = event ? `/diagnostics/errors/${event.id}/export` : '/diagnostics/export'
  const params = event
    ? { screenshots: includeScreenshots.value ? '1' : '0' }
    : {
        at: center,
        start: exportRange.value[0],
        end: exportRange.value[1],
        screenshots: includeScreenshots.value ? '1' : '0'
      }
  try {
    const response = await axios.get(`${import.meta.env.VITE_HTTP_URL}${path}`, {
      params,
      responseType: 'blob'
    })
    const date = new Date(center)
    const stamp = `${date.getFullYear()}${String(date.getMonth() + 1).padStart(2, '0')}${String(date.getDate()).padStart(2, '0')}-${String(date.getHours()).padStart(2, '0')}${String(date.getMinutes()).padStart(2, '0')}${String(date.getSeconds()).padStart(2, '0')}`
    downloadBundle(response.data, event ? `error-archive-${event.id}.zip` : `logs-${stamp}.zip`)
    showExportDialog.value = false
  } catch {
    exportError.value = '导出失败，请稍后重试'
  } finally {
    exporting.value = false
  }
}

function downloadBundle(blob, filename) {
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  document.body.appendChild(link)
  link.click()
  link.remove()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

function toggleEvent(id, checked) {
  if (archiveBusy.value) return
  const ids = new Set(selectedEventIds.value)
  if (checked) ids.add(id)
  else ids.delete(id)
  selectedEventIds.value = [...ids]
}

function toggleAllEvents(checked) {
  if (archiveBusy.value) return
  selectedEventIds.value = checked ? events.value.map((event) => event.id) : []
}

async function exportSelected(withScreenshots = true) {
  if (archiveBusy.value || eventLoading.value || !selectedEvents.value.length) return
  const targets = [...selectedEvents.value]
  exporting.value = true
  exportError.value = ''
  let writer
  try {
    if (targets.length === 1) {
      const event = targets[0]
      const response = await axios.get(
        `${import.meta.env.VITE_HTTP_URL}/diagnostics/errors/${event.id}/export`,
        { params: { screenshots: withScreenshots ? '1' : '0' }, responseType: 'blob' }
      )
      downloadBundle(response.data, `error-archive-${event.id}.zip`)
      return
    }
    const { BlobReader, BlobWriter, ZipWriter } = await import('@zip.js/zip.js')
    writer = new ZipWriter(new BlobWriter('application/zip'), { useWebWorkers: false })
    for (const event of targets) {
      const response = await axios.get(
        `${import.meta.env.VITE_HTTP_URL}/diagnostics/errors/${event.id}/export`,
        { params: { screenshots: withScreenshots ? '1' : '0' }, responseType: 'blob' }
      )
      await writer.add(`error-archive-${event.id}.zip`, new BlobReader(response.data), { level: 0 })
    }
    const blob = await writer.close()
    writer = null
    downloadBundle(blob, `error-archives-${targets.length}.zip`)
  } catch {
    exportError.value = '选中归档导出失败，未下载文件，请刷新归档后重试'
  } finally {
    if (writer) await writer.close().catch(() => {})
    exporting.value = false
  }
}

async function analyzeEvent() {
  const event = activeEvent.value
  if (!event || analysisLoading.value) return
  analysisLoading.value = true
  analysisError.value = ''
  analysisText.value = ''
  try {
    const response = await axios.post(
      `${import.meta.env.VITE_HTTP_URL}/diagnostics/errors/${event.id}/analyze`,
      {},
      { headers: { 'X-Mower-Diagnostics': '1' } }
    )
    if (activeEventId.value === event.id) analysisText.value = response.data.analysis || ''
  } catch (error) {
    if (activeEventId.value === event.id) {
      analysisError.value = error.response?.data?.error || 'AI 分析失败，请检查模型设置后重试'
    }
  } finally {
    analysisLoading.value = false
  }
}

function confirmDeleteSelected() {
  if (archiveBusy.value || eventLoading.value || !selectedEvents.value.length) return
  pendingDeleteEvents.value = [...selectedEvents.value]
  deleteError.value = ''
}

function handleDeleteModal(show) {
  if (!show && !deleting.value) {
    pendingDeleteEvents.value = null
    deleteError.value = ''
  }
}

async function deleteEvent() {
  const targets = [...(pendingDeleteEvents.value || [])]
  if (!targets.length || archiveBusy.value) return
  deleting.value = true
  deleteError.value = ''
  ++eventRequestVersion
  eventLoading.value = false
  const removed = new Set()
  const failed = []
  try {
    for (const event of targets) {
      try {
        await axios.delete(`${import.meta.env.VITE_HTTP_URL}/diagnostics/errors/${event.id}`, {
          headers: { 'X-Mower-Diagnostics': '1' }
        })
        removed.add(event.id)
      } catch (error) {
        if (error.response?.status === 404) removed.add(event.id)
        else failed.push(event)
      }
    }
    events.value = events.value.filter((item) => !removed.has(item.id))
    selectedEventIds.value = selectedEventIds.value.filter((id) => !removed.has(id))
    pendingDeleteEvents.value = failed.length ? failed : null
    if (failed.length)
      deleteError.value = `已删除 ${removed.size} 条归档，${failed.length} 条删除失败，请重试。`
    if (removed.has(activeEventId.value)) {
      if (events.value.length) await selectEvent(events.value[0])
      else {
        ++requestVersion
        activeEventId.value = ''
        logLoading.value = false
        clearEvidence()
      }
    }
  } finally {
    deleting.value = false
  }
}

onUnmounted(() => {
  ++requestVersion
  ++eventRequestVersion
})

onMounted(() => {
  watch(
    imagePath,
    async (path, _, onCleanup) => {
      imageUrl.value = ''
      imageFailed.value = false
      if (!path) return
      const controller = new AbortController()
      let url = ''
      onCleanup(() => {
        controller.abort()
        if (url) URL.revokeObjectURL(url)
      })
      try {
        const response = await axios.get(`${import.meta.env.VITE_HTTP_URL}/screenshots/${path}`, {
          responseType: 'blob',
          signal: controller.signal,
          timeout: 10000
        })
        if (controller.signal.aborted) return
        url = URL.createObjectURL(response.data)
        imageUrl.value = url
      } catch {
        if (!controller.signal.aborted) imageFailed.value = true
      }
    },
    { immediate: true }
  )
  loadEvents()
  watch(
    historyAt,
    (at) => {
      if (!route || route.name === 'log_schedule') loadWindow(at ?? Date.now())
    },
    { immediate: true }
  )
})
</script>

<template>
  <main class="schedule-page">
    <header class="page-heading">
      <div>
        <h1>日志调度</h1>
        <p>按时间查看日志与画面。发生错误时，前后各 5 分钟的截图会单独保存。</p>
      </div>
      <SessionLink class="back-link" to="/">返回运行日志</SessionLink>
    </header>

    <div class="browse-tabs" role="tablist" aria-label="日志来源">
      <button
        id="time-tab"
        type="button"
        role="tab"
        :aria-selected="browseMode === 'time'"
        :tabindex="browseMode === 'time' ? 0 : -1"
        aria-controls="log-workspace"
        @click="setBrowseMode('time')"
        @keydown="onTabKeydown"
      >
        按时间查看
      </button>
      <button
        id="archives-tab"
        type="button"
        role="tab"
        :aria-selected="browseMode === 'archives'"
        :tabindex="browseMode === 'archives' ? 0 : -1"
        aria-controls="log-workspace"
        @click="setBrowseMode('archives')"
        @keydown="onTabKeydown"
      >
        异常归档 <span>{{ events.length }}</span>
      </button>
    </div>

    <section class="time-bar mower-surface-panel" aria-label="日志浏览操作">
      <template v-if="browseMode === 'time'">
        <n-button secondary :disabled="loadedAt <= 0" @click="moveWindow(-1)"
          >← 前 10 分钟</n-button
        >
        <div class="time-field">
          <label for="schedule-time">查看时间</label>
          <n-date-picker
            id="schedule-time"
            v-model:value="queryAt"
            type="datetime"
            :clearable="false"
          />
        </div>
        <n-button type="primary" :loading="logLoading" @click="loadWindow()">查看</n-button>
        <n-button secondary :disabled="loadedAt >= Date.now()" @click="moveWindow(1)"
          >后 10 分钟 →</n-button
        >
        <n-button secondary @click="jumpToNow">跳到现在</n-button>
      </template>
      <n-button
        secondary
        :loading="logLoading"
        :disabled="browseMode === 'archives' && !activeEvent"
        @click="refreshLogs"
        >刷新日志</n-button
      >
      <n-space v-if="browseMode === 'time'" class="export-button">
        <n-button secondary :disabled="!canExport" :loading="exporting" @click="beginExport(true)">
          导出日志与截图
        </n-button>
        <n-button secondary :disabled="!canExport" :loading="exporting" @click="beginExport(false)">
          仅导出日志
        </n-button>
      </n-space>
      <div v-else class="archive-actions">
        <n-button
          secondary
          type="error"
          :disabled="eventLoading || archiveBusy || !selectedEvents.length"
          @click="confirmDeleteSelected"
        >
          删除选中
        </n-button>
        <n-button
          secondary
          :disabled="eventLoading || archiveBusy || !selectedEvents.length"
          :loading="exporting"
          @click="exportSelected(true)"
        >
          导出选中
        </n-button>
        <n-button
          secondary
          :disabled="eventLoading || archiveBusy || !selectedEvents.length"
          :loading="exporting"
          @click="exportSelected(false)"
        >
          仅导出选中日志
        </n-button>
      </div>
    </section>
    <p class="export-hint">
      所有日志导出均附带当前保存的排班表 JSON，以及导出时的 Mower 版本信息。
      导出的截图是原始画面，未经脱敏，分享前请检查账号等信息。
    </p>
    <p v-if="exportError && !showExportDialog" class="export-error" role="alert">
      {{ exportError }}
    </p>

    <n-modal
      v-model:show="showExportDialog"
      preset="card"
      title="选择导出范围"
      style="width: min(600px, calc(100vw - 32px))"
      :closable="!exporting"
      :mask-closable="!exporting"
      :close-on-esc="!exporting"
    >
      <n-space vertical :size="16">
        <p class="export-hint">
          默认导出查看时间前 1 小时、后 5 分钟的记录，可修改起止时间，单次最多 7 天。
        </p>
        <n-space>
          <n-button
            v-for="hours in [1, 6, 24]"
            :key="hours"
            :disabled="exporting"
            @click="setExportHours(hours)"
          >
            查看时间前 {{ hours }} 小时
          </n-button>
        </n-space>
        <div>
          <label for="export-time-range">导出起止时间</label>
          <n-date-picker
            id="export-time-range"
            v-model:value="exportRange"
            type="datetimerange"
            :clearable="false"
            :disabled="exporting"
          />
        </div>
        <n-checkbox v-model:checked="includeScreenshots" :disabled="exporting">
          包含截图（长时段的文件可能较大）
        </n-checkbox>
        <p class="export-hint">仅导出仍保留的记录，已清理的日志和截图无法恢复。</p>
        <p v-if="exportRangeError || exportError" class="export-error" role="alert">
          {{ exportRangeError || exportError }}
        </p>
      </n-space>
      <template #action>
        <n-space justify="end">
          <n-button :disabled="exporting" @click="showExportDialog = false">取消</n-button>
          <n-button
            type="primary"
            :loading="exporting"
            :disabled="!!exportRangeError"
            @click="exportWindow"
          >
            导出所选时段
          </n-button>
        </n-space>
      </template>
    </n-modal>

    <div
      id="log-workspace"
      class="workspace"
      :class="{ 'with-archives': browseMode === 'archives' }"
      role="tabpanel"
      :aria-labelledby="browseMode === 'time' ? 'time-tab' : 'archives-tab'"
    >
      <aside
        v-if="browseMode === 'archives'"
        class="panel events-panel mower-surface-panel"
        aria-label="异常记录"
      >
        <div class="panel-heading">
          <div>
            <span class="section-kicker">已归档</span>
            <h2>异常记录</h2>
          </div>
          <n-button secondary :loading="eventLoading" :disabled="archiveBusy" @click="loadEvents">
            刷新归档
          </n-button>
        </div>
        <p class="panel-intro">选择记录，查看对应日志和留存画面。</p>
        <div v-if="eventError" class="state-message error" role="alert">{{ eventError }}</div>
        <LoadingSkeleton v-if="eventsBusy" class="event-list" label="正在读取异常记录">
          <template v-if="skeletonShape.events">
            <n-checkbox>
              全选（已选 0 /
              <span class="skeleton-bone skeleton-text" style="--skeleton-w: 1em" />）
            </n-checkbox>
            <div v-for="(width, index) in skeletonRows('events')" :key="index" class="event-row">
              <n-checkbox />
              <button type="button" class="event-card">
                <span class="event-time"
                  ><span class="skeleton-bone skeleton-text" style="--skeleton-w: 9em"
                /></span>
                <span class="event-message"
                  ><span
                    class="skeleton-bone skeleton-text"
                    :style="{ '--skeleton-w': `${width}%` }"
                /></span>
                <span class="event-foot"
                  ><span class="skeleton-bone skeleton-text" style="--skeleton-w: 4em"
                /></span>
                <span class="event-arrow">查看记录 →</span>
              </button>
            </div>
          </template>
        </LoadingSkeleton>
        <div v-else-if="!events.length && !eventError" class="state-message">暂无异常记录</div>
        <PanelList v-else-if="events.length" :time-zone="localTimeZone()" class="event-list">
          <n-checkbox
            :checked="allEventsSelected"
            :indeterminate="selectedEvents.length > 0 && !allEventsSelected"
            :disabled="archiveBusy"
            @update:checked="toggleAllEvents"
          >
            全选（已选 {{ selectedEvents.length }} / {{ events.length }}）
          </n-checkbox>
          <div v-for="event in events" :key="event.id" class="event-row">
            <n-checkbox
              :checked="selectedEventIds.includes(event.id)"
              :disabled="archiveBusy"
              :aria-label="`选择 ${formatTime(event.time_ns)} 的异常记录`"
              @update:checked="toggleEvent(event.id, $event)"
            />
            <button
              type="button"
              class="event-card"
              :class="{ selected: activeEventId === event.id }"
              :aria-pressed="activeEventId === event.id"
              @click="selectEvent(event)"
            >
              <span class="event-time">{{ formatTime(event.time_ns) }}</span>
              <span class="event-message">{{ event.message }}</span>
              <span class="event-foot">
                <template v-if="event.error_count > 1">{{ event.error_count }} 次异常 · </template>
                {{ event.screenshots.length }} 张截图
              </span>
              <span class="event-arrow" aria-hidden="true">查看记录 →</span>
            </button>
          </div>
        </PanelList>
      </aside>

      <section class="panel logs-panel mower-surface-panel" aria-label="日志时间线">
        <div class="panel-heading">
          <div>
            <span class="section-kicker">{{ activeEvent ? '异常窗口' : '时间窗口' }}</span>
            <h2>日志时间线</h2>
          </div>
          <span class="count-pill">
            <span v-if="logsBusy" class="skeleton-bone skeleton-text" style="--skeleton-w: 1.2em" />
            <template v-else>{{ visibleLogs.length }}</template>
          </span>
        </div>
        <p class="panel-intro">
          {{
            browseMode === 'archives' && !activeEvent
              ? '选择一条异常记录查看日志与画面'
              : windowLabel
          }}
        </p>
        <div v-if="activeEvent" class="ai-analysis">
          <n-button type="primary" secondary :loading="analysisLoading" @click="analyzeEvent">
            AI 分析原因与排班建议
          </n-button>
          <p>
            点击后会向已配置的模型服务发送这条异常摘要和最多 30
            条精简日志；程序会尝试隐藏常见密钥字段，不发送截图。在线服务会接收这些文字，请先确认日志没有其他敏感内容。
          </p>
          <p v-if="analysisError" class="state-message error" role="alert">{{ analysisError }}</p>
          <pre v-if="analysisText" class="ai-analysis-result">{{ analysisText }}</pre>
        </div>
        <div class="log-filters">
          <n-input
            v-model:value="searchText"
            clearable
            placeholder="搜索日志内容"
            aria-label="搜索日志内容"
          />
          <n-select v-model:value="levelFilter" :options="levelOptions" aria-label="筛选日志级别" />
        </div>
        <p v-if="activeEvent?.truncated" class="window-notice">
          此归档达到保存上限，部分截图或日志已省略。
        </p>
        <p v-if="truncated" class="window-notice">
          当前显示此时段最近 1000 条日志，导出可获取完整日志。
        </p>
        <div v-if="logError" class="state-message error" role="alert">{{ logError }}</div>
        <LoadingSkeleton v-if="logsBusy" class="log-list" label="正在读取日志">
          <article v-for="(width, index) in skeletonRows('logs')" :key="index" class="log-entry">
            <div class="log-meta">
              <time><span class="skeleton-bone skeleton-text" style="--skeleton-w: 4.6em" /></time>
              <span class="level"
                ><span class="skeleton-bone skeleton-text" style="--skeleton-w: 3em"
              /></span>
            </div>
            <div class="log-body">
              <p>
                <span
                  class="skeleton-bone skeleton-text"
                  :style="{ '--skeleton-w': `${width}%` }"
                />
              </p>
            </div>
          </article>
        </LoadingSkeleton>
        <div v-else-if="!visibleLogs.length && !logError" class="state-message">
          {{
            logs.length
              ? '没有符合筛选条件的日志'
              : browseMode === 'archives' && !activeEvent
                ? '暂无选中的异常记录'
                : '这个时间段没有日志，可查看前后时段或跳到现在'
          }}
        </div>
        <PanelList v-else-if="visibleLogs.length" class="log-list">
          <article v-for="entry in visibleLogs" :key="entry.index" class="log-entry">
            <div class="log-meta">
              <time v-bind="tipProps(entry.time)">{{ entry.time.slice(11) }}</time>
              <span class="level" :class="entry.level.toLowerCase()">{{ entry.level }}</span>
            </div>
            <div class="log-body">
              <p>{{ entry.summary }}</p>
              <details v-if="entry.detail">
                <summary>查看详细信息</summary>
                <pre>{{ entry.detail }}</pre>
              </details>
            </div>
            <button
              v-if="entry.screenshot"
              type="button"
              class="image-action"
              @click="showScreenshot(entry.screenshot)"
            >
              查看画面 →
            </button>
          </article>
        </PanelList>
      </section>

      <section class="panel image-panel mower-surface-panel" aria-label="关联截图">
        <div class="panel-heading">
          <div>
            <span class="section-kicker">画面证据</span>
            <h2>关联截图</h2>
          </div>
          <span v-if="screenshotSkeleton" class="count-pill">
            <span class="skeleton-bone skeleton-text" style="--skeleton-w: 2.4em" />
          </span>
          <span v-else-if="screenshots.length" class="count-pill">
            {{ imageIndex + 1 }} / {{ screenshots.length }}
          </span>
        </div>
        <p v-if="screenshotSkeleton" class="panel-intro">
          <span class="skeleton-bone skeleton-text" style="--skeleton-w: 9em" />
        </p>
        <p v-else class="panel-intro">{{ imageCaption }}</p>
        <div class="image-stage">
          <span v-if="screenshotSkeleton" class="skeleton-bone image-placeholder" />
          <div v-else-if="!imagePath" class="image-empty">
            <strong>{{ logLoading ? '正在读取画面…' : '暂无截图' }}</strong>
            <span>普通截图可能已过期清理，异常归档单独保留。</span>
          </div>
          <div v-else-if="imageFailed" class="image-empty">截图文件暂时无法读取</div>
          <div v-else-if="!imageUrl" class="image-empty">正在读取画面…</div>
          <ScreenshotPreviewImage
            v-else
            :key="imagePath"
            ref="shotImage"
            class="shot-image"
            :src="imageUrl"
            alt="所选时间的游戏截图"
            object-fit="contain"
            show-toolbar-tooltip
            @error="imageFailed = true"
          />
        </div>
        <div v-if="screenshotSkeleton" class="image-navigation" inert>
          <n-button secondary>上一张</n-button>
          <span class="skeleton-bone image-navigation__placeholder" />
          <n-button secondary>下一张</n-button>
        </div>
        <div v-else-if="screenshots.length" class="image-navigation">
          <n-button secondary :disabled="imageIndex === 0" @click="moveImage(-1)">上一张</n-button>
          <input
            v-model.number="imageIndex"
            type="range"
            min="0"
            :max="screenshots.length - 1"
            aria-label="选择当前窗口中的截图"
            @input="onImageSeek"
          />
          <n-button
            secondary
            :disabled="imageIndex === screenshots.length - 1"
            @click="moveImage(1)"
          >
            下一张
          </n-button>
        </div>
        <span v-if="screenshotSkeleton" class="open-image" aria-hidden="true">打开原图 ↗</span>
        <button v-else-if="imageUrl" type="button" class="open-image" @click="openImagePreview">
          打开原图 ↗
        </button>
      </section>
    </div>

    <n-modal
      :show="pendingDeleteEvents !== null"
      preset="card"
      title="删除选中归档"
      :style="deleteDialogStyle"
      :closable="!deleting"
      :mask-closable="!deleting"
      :close-on-esc="!deleting"
      @update:show="handleDeleteModal"
    >
      <p v-if="pendingDeleteEvents !== null" class="delete-prompt">
        确定删除选中的 {{ pendingDeleteEvents.length }} 条异常归档及其日志、截图吗？
        删除后无法恢复，确认后新产生的归档会保留。
      </p>
      <p v-if="deleteError" class="delete-error" role="alert">{{ deleteError }}</p>
      <template #footer>
        <div class="delete-actions">
          <n-button :disabled="deleting" @click="handleDeleteModal(false)">取消</n-button>
          <n-button type="error" :loading="deleting" @click="deleteEvent"> 删除选中 </n-button>
        </div>
      </template>
    </n-modal>
  </main>
</template>

<style scoped>
/* 滚动区已有固定宽高。只隔离尺寸，布局隔离会让版本水印随页面滚动。 */
:global(.layout-content-container > .n-layout-scroll-container:has(> .schedule-page)) {
  contain: size;
}

.archive-actions {
  margin-left: auto;
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.events-panel .panel-heading {
  flex-wrap: wrap;
}

.export-hint {
  margin: 0;
  line-height: 1.6;
}

.ai-analysis {
  margin: 12px 0;
}

.ai-analysis p {
  margin: 8px 0;
  font-size: 12px;
  opacity: 0.8;
}

.ai-analysis-result {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  font: inherit;
  line-height: 1.6;
}

.schedule-page {
  box-sizing: border-box;
  width: 100%;
  max-width: 1760px;
  min-height: 100%;
  margin: 0 auto;
  padding: clamp(16px, 2.5vw, 30px);
  padding-inline: clamp(16px, 3.33cqi, 40px);
}

.page-heading,
.time-bar,
.panel-heading,
.log-meta,
.image-navigation {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.page-heading {
  flex-wrap: wrap;
  gap: 12px 20px;
  margin-bottom: 20px;
}
.section-kicker {
  color: var(--mower-primary);
  font-size: 12px;
  font-weight: 700;
  letter-spacing: 0.06em;
}
h1 {
  margin: 5px 0 6px;
  font-size: clamp(25px, 2.5vw, 32px);
  line-height: 1.2;
  text-wrap: balance;
}
h2 {
  margin: 4px 0 0;
  font-size: 17px;
  line-height: 1.3;
}
.page-heading p,
.panel-intro {
  margin: 0;
  opacity: 0.65;
  text-wrap: pretty;
}
.back-link,
.open-image {
  color: var(--mower-primary);
  text-decoration: none;
  white-space: nowrap;
}
.open-image {
  background: none;
  border: none;
  padding: 0;
  font: inherit;
  cursor: pointer;
}
.back-link {
  flex-shrink: 0;
  margin-left: auto;
  padding: 10px;
  min-height: 40px;
  box-sizing: border-box;
}
.back-link:hover,
.open-image:hover {
  text-decoration: underline;
}

.time-bar {
  flex-wrap: wrap;
  justify-content: flex-start;
  gap: 10px;
  padding: 14px 16px;
  margin-bottom: 16px;
  border-radius: calc(14px * var(--mower-corner-scale));
  corner-shape: var(--mower-corner-shape);
}
.time-field {
  display: flex;
  align-items: center;
  gap: 10px;
}
.time-field label {
  font-weight: 600;
  white-space: nowrap;
}
.time-field :deep(.n-date-picker) {
  min-width: 210px;
}
.browse-tabs {
  display: flex;
  gap: 6px;
  margin-bottom: 14px;
}
.browse-tabs button {
  min-height: 40px;
  padding: 8px 16px;
  border: 0;
  border-radius: calc(8px * var(--mower-corner-scale));
  corner-shape: var(--mower-corner-shape);
  background: transparent;
  color: inherit;
  font: inherit;
  cursor: pointer;
}
.browse-tabs button:hover {
  background: var(--mower-control-hover);
}
.browse-tabs button[aria-selected='true'] {
  background: var(--mower-control-surface);
  color: var(--mower-primary);
  font-weight: 700;
  box-shadow: inset 0 -2px var(--mower-primary);
}
.browse-tabs button:focus-visible {
  outline: 2px solid var(--mower-primary);
  outline-offset: 2px;
}
.browse-tabs span {
  margin-left: 4px;
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}
.window-notice {
  color: var(--mower-warning);
  font-size: 12px;
  line-height: 1.5;
}
.export-button {
  margin-left: auto;
}
.export-error {
  margin: -6px 0 14px;
  color: var(--mower-error);
  font-size: 13px;
}

.workspace {
  display: grid;
  grid-template-columns: minmax(0, 1.5fr) minmax(280px, 1fr);
  align-items: start;
  gap: 16px;
}
.workspace.with-archives {
  grid-template-columns: minmax(215px, 0.7fr) minmax(330px, 1.3fr) minmax(310px, 1fr);
}
.panel {
  min-width: 0;
  padding: 18px;
  border-radius: calc(16px * var(--mower-corner-scale));
  corner-shape: var(--mower-corner-shape);
  box-shadow: 0 2px 12px rgba(0, 0, 0, 0.035);
}
.panel-heading {
  gap: 12px;
}
.count-pill {
  min-width: 28px;
  padding: 4px 9px;
  border-radius: 99px;
  background: var(--mower-control-surface);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  text-align: center;
}
.panel-intro {
  min-height: 34px;
  margin-top: 8px;
  font-size: 12px;
}
.event-list,
.log-list {
  max-height: min(68vh, 700px);
  overflow-y: auto;
  scrollbar-width: thin;
}
.event-list {
  display: grid;
  gap: 0;
}
.event-row {
  display: flex;
  align-items: center;
  gap: 4px;
  border-top: 1px solid var(--mower-divider);
}
.event-card {
  display: grid;
  grid-template-columns: 1fr auto;
  flex: 1;
  min-width: 0;
  gap: 5px 10px;
  padding: 12px 8px;
  border: 0;
  background: transparent;
  color: inherit;
  font: inherit;
  text-align: left;
  cursor: pointer;
  transition-property: background-color, box-shadow, scale;
  transition-duration: 0.16s;
}
.event-card:hover {
  background: var(--mower-control-hover);
}
.event-card:active {
  scale: 0.96;
}
.event-card:focus-visible,
.image-action:focus-visible {
  outline: 2px solid var(--mower-primary);
  outline-offset: 2px;
}
.event-card.selected {
  background: var(--mower-control-surface);
  box-shadow: inset 3px 0 var(--mower-primary);
}
.delete-prompt {
  margin: 0 0 14px;
  line-height: 1.55;
}
.delete-error {
  margin: 12px 0 0;
  color: var(--mower-error);
}
.delete-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}
.event-time,
.log-meta time {
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  opacity: 0.7;
}
.event-message {
  grid-column: 1 / -1;
  display: -webkit-box;
  overflow: hidden;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
  font-weight: 600;
  line-height: 1.45;
  overflow-wrap: anywhere;
}
.event-foot {
  color: var(--mower-primary);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}
.event-arrow {
  grid-column: 2;
  grid-row: 3;
  color: var(--mower-primary);
  font-size: 12px;
}

.log-filters {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 120px;
  gap: 8px;
  margin: 4px 0 12px;
}
.log-entry {
  display: grid;
  grid-template-columns: 78px minmax(0, 1fr);
  gap: 6px 12px;
  padding: 12px 2px;
  border-top: 1px solid var(--mower-divider);
}
.log-meta {
  align-items: flex-start;
  flex-direction: column;
  justify-content: flex-start;
  gap: 5px;
}
.level {
  font-size: 10px;
  font-weight: 700;
  letter-spacing: 0.02em;
}
.level.error,
.level.critical {
  color: var(--mower-error);
}
.level.warning {
  color: var(--mower-warning);
}
.level.info {
  color: var(--mower-primary);
}
.log-body {
  min-width: 0;
}
.log-body p {
  margin: 0;
  line-height: 1.5;
  overflow-wrap: anywhere;
  user-select: text;
}
.log-body details {
  margin-top: 7px;
  opacity: 0.75;
}
.log-body summary {
  width: fit-content;
  cursor: pointer;
  font-size: 12px;
}
.log-body pre {
  max-height: 240px;
  overflow: auto;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  font-size: 11px;
  user-select: text;
}
.image-action {
  grid-column: 2;
  width: fit-content;
  min-height: 40px;
  padding: 0 8px;
  border: 0;
  border-radius: calc(6px * var(--mower-corner-scale));
  corner-shape: var(--mower-corner-shape);
  background: none;
  color: var(--mower-primary);
  font: inherit;
  font-size: 12px;
  cursor: pointer;
}
.image-action:hover {
  background: var(--mower-control-hover);
}
.state-message {
  padding: 28px 12px;
  border-radius: calc(10px * var(--mower-corner-scale));
  corner-shape: var(--mower-corner-shape);
  background: var(--mower-control-surface);
  text-align: center;
  opacity: 0.7;
}
.state-message.error {
  color: var(--mower-error);
  opacity: 1;
}

.image-stage {
  display: grid;
  min-height: 250px;
  max-height: min(56vh, 600px);
  place-items: center;
  overflow: hidden;
  border-radius: calc(10px * var(--mower-corner-scale));
  corner-shape: var(--mower-corner-shape);
  background: var(--mower-control-surface);
}
.image-placeholder {
  align-self: stretch;
  justify-self: stretch;
  min-height: 250px;
  border-radius: inherit;
}
/* 与滑块同高：滑块至少 40px，上下各有 2px 外边距。 */
.image-navigation__placeholder {
  flex: 1;
  min-width: 40px;
  height: 6px;
  margin: 19px 0;
  border-radius: 3px;
}
.image-empty {
  display: grid;
  gap: 6px;
  max-width: 240px;
  padding: 32px;
  text-align: center;
}
.image-empty strong {
  font-size: 14px;
}
.image-empty span {
  font-size: 12px;
  opacity: 0.6;
}
.shot-image {
  display: flex;
  align-items: center;
  justify-content: center;
  max-width: 100%;
  max-height: min(56vh, 600px);
}
.shot-image :deep(img) {
  display: block;
  max-width: 100%;
  max-height: min(56vh, 600px);
  width: auto;
  height: auto;
  object-fit: contain;
  border-radius: calc(4px * var(--mower-corner-scale));
  corner-shape: var(--mower-corner-shape);
  /* 细边颜色跟随文字颜色，深色主题下自动变成浅色细边。 */
  outline: 1px solid color-mix(in srgb, var(--mower-text, #333639) 10%, transparent);
}
.image-navigation {
  gap: 8px;
  margin-top: 12px;
}
.image-navigation input {
  flex: 1;
  min-width: 40px;
  min-height: 40px;
  accent-color: var(--mower-primary);
}
.open-image {
  display: inline-flex;
  align-items: center;
  min-height: 40px;
  margin-top: 10px;
}

@container main-content (max-width: 1160px) {
  .workspace,
  .workspace.with-archives {
    grid-template-columns: minmax(0, 1.5fr) minmax(0, 1fr);
  }
  .events-panel {
    grid-column: 1 / -1;
  }
  .event-list {
    max-height: 200px;
    overflow-y: auto;
  }
  .event-card {
    grid-template-columns: 150px minmax(0, 1fr) auto auto;
    align-items: center;
    gap: 12px;
  }
  .event-message,
  .event-arrow {
    grid-column: auto;
    grid-row: auto;
  }
  .event-message {
    -webkit-line-clamp: 1;
  }
  .logs-panel {
    grid-column: 1;
  }
  .image-panel {
    grid-column: 2;
  }
}

@container main-content (max-width: 730px) {
  .workspace,
  .workspace.with-archives {
    grid-template-columns: minmax(0, 1fr);
  }
  .events-panel,
  .logs-panel,
  .image-panel {
    grid-column: 1;
  }
  .image-panel {
    grid-row: 2;
  }
  .logs-panel {
    grid-row: 1;
  }
  .with-archives .events-panel {
    grid-row: 1;
  }
  .with-archives .logs-panel {
    grid-row: 2;
  }
  .with-archives .image-panel {
    grid-row: 3;
  }
  .log-list {
    max-height: 480px;
  }
  .event-card {
    grid-template-columns: 1fr auto;
  }
  .event-message {
    grid-column: 1 / -1;
    -webkit-line-clamp: 2;
  }
  .event-arrow {
    grid-column: 2;
    grid-row: 3;
  }
  .export-button,
  .archive-actions {
    margin-left: 0;
  }
}

@container main-content (max-width: 440px) {
  .page-heading {
    align-items: flex-start;
  }
  .time-field {
    width: 100%;
    align-items: flex-start;
    flex-direction: column;
  }
  .time-field :deep(.n-date-picker) {
    width: 100%;
  }
  .panel {
    padding: 14px;
  }
}
</style>
