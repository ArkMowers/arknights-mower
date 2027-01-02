<script setup>
defineOptions({ name: 'MowerLogPage' })

import { storeToRefs } from 'pinia'
import {
  computed,
  inject,
  nextTick,
  onBeforeUnmount,
  onMounted,
  onUnmounted,
  provide,
  ref,
  shallowRef,
  useId,
  watch
} from 'vue'
import { useDialog, useMessage } from 'naive-ui'
import { routeLocationKey, routerKey } from 'vue-router'

import { useMowerStore } from '@/stores/mower'
import { useGuiStore } from '@/stores/gui'
import { useLogBackgroundStore } from '@/stores/logBackground'
import { dailyStatusExpiry, logViewMenuKey, useLogWorkspaceStore } from '@/stores/logWorkspace'
import { useConfigStore } from '@/stores/config'
import {
  clampScreenshotHeight,
  clampTaskHeight,
  fitRailLayout,
  logLayoutZoom,
  logMinHeight,
  PANE_MIN_HEIGHT,
  RAIL_GAP,
  RAIL_LAYOUT_MIN_WIDTH,
  RAIL_LOG_MIN_SHARE,
  RAIL_LOG_MIN_WIDTH,
  RAIL_MAX_WIDTH,
  RAIL_MIN_WIDTH,
  RESIZER_HEIGHT,
  SCREENSHOT_MAX_HEIGHT,
  STACKED_SCREENSHOT_MAX_WIDTH
} from '@/utils/logLayout'
import { tipProps } from '@/utils/hoverTips'
import { latestLogDate } from '@/utils/logSource'
import { createScreenshotPreview } from '@/utils/screenshotPreview'
import { windowMinimizedKey } from '@/window-shell/context.js'
import { bootRevealed, holdBoot } from '@/boot/bootScreen'
import StartSchedule from '@/components/StartSchedule.vue'
import LogOutput from '@/components/LogOutput.vue'
import LogDailyStatus from '@/components/LogDailyStatus.vue'
import LogOperator from '@/components/LogOperator.vue'
import ScreenshotPreviewImage from '@/components/ScreenshotPreviewImage.vue'
import SessionLink from '@/components/SessionLink.vue'
import TaskActionSubjects from '@/components/TaskActionSubjects.vue'
import mastery0 from '@/assets/growth/mastery-0.png?url&no-inline'
import mastery1 from '@/assets/growth/mastery-1.png?url&no-inline'
import mastery2 from '@/assets/growth/mastery-2.png?url&no-inline'
import mastery3 from '@/assets/growth/mastery-3.png?url&no-inline'
import { usePlanStore } from '@/stores/plan'
import { queueTaskRoom, queueTaskRows } from '@/utils/taskPresentation'
import { defaultPause, submitManualTask } from '@/utils/manualTask'
import { publicAsset } from '@/utils/publicAsset'
import { useResolvedTheme } from '@/composables/theme'
import { getDailyStatusItems, hasDailyStatusTasks } from '@/configuration/dailyStatus'
import { resolveLegacyHash } from '@/configuration/catalog'
import { parseRunningLogLayout } from '@/utils/logLayoutConfig'
const mower_store = useMowerStore()
const config_store = useConfigStore()
const logBackground = useLogBackgroundStore()
const workspace = useLogWorkspaceStore()
const startup_reveal = ref(!workspace.visited)
const page_visible = ref(!document.hidden)
const { taskQueueDisplay, runningLogLayout } = storeToRefs(useGuiStore())
const { operators, plan } = storeToRefs(usePlanStore())
const operator_names = computed(() => operators.value.map((operator) => operator.value))
const mastery_icons = [mastery0, mastery1, mastery2, mastery3]
const {
  running,
  status: worker_status,
  plan_condition,
  log_lines,
  task_list,
  pending_start,
  waiting,
  stop_after_round,
  maintenance_pause,
  status_ready,
  log_history_ready
} = storeToRefs(mower_store)
const show_task_names = computed(() => taskQueueDisplay.value === 'names')
const task_rows = computed(() =>
  queueTaskRows(task_list.value, operator_names.value, plan.value, show_task_names.value)
)
const task_calendar_day = ref(browser_calendar_day())
const task_date_hint = ref(null)
watch(task_rows, (rows) => {
  if (task_date_hint.value !== null && !rows.some((row) => row.key === task_date_hint.value)) {
    task_date_hint.value = null
  }
})

function browser_calendar_day() {
  const now = new Date()
  const month = String(now.getMonth() + 1).padStart(2, '0')
  const day = String(now.getDate()).padStart(2, '0')
  return `${now.getFullYear()}-${month}-${day}`
}

function set_task_date_hint(key, show) {
  if (show) task_date_hint.value = key
  else if (task_date_hint.value === key) task_date_hint.value = null
}

const { clear_legacy_logs, get_tasks, get_running, start_task_polling, stop_task_polling } =
  mower_store
const axios = inject('axios')
const submitting_pause = ref(false)
const checking_pause = ref(false)
const pause_pending = computed(
  () =>
    submitting_pause.value ||
    checking_pause.value ||
    task_list.value.some((task) => task.quick_pause)
)
watch(
  task_list,
  () => {
    checking_pause.value = false
  },
  { flush: 'sync' }
)
const cancelling_pause = ref(false)
const pause_end = computed(() =>
  maintenance_pause.value?.end ? new Date(maintenance_pause.value.end).toLocaleTimeString() : ''
)

async function pause_now() {
  if (!running.value || waiting.value || maintenance_pause.value || pause_pending.value) return
  submitting_pause.value = true
  try {
    const result = await submitManualTask(axios, {
      ...defaultPause,
      quick_pause: true,
      time: new Date(),
      plan: {},
      meta_data: ''
    })
    // 请求结果不明时也要读取提交后的队列，避免旧响应放开重复提交。
    checking_pause.value = true
    void get_tasks({ fresh: true })
    if (!result.success) {
      db_message.error(result.message)
      return
    }
    db_message.success(`已添加 ${defaultPause.duration_minutes} 分钟的暂停任务`)
    void get_running()
  } finally {
    submitting_pause.value = false
  }
}

async function cancel_pause() {
  const id = maintenance_pause.value?.id
  if (!id || cancelling_pause.value) return
  cancelling_pause.value = true
  try {
    await mower_store.cancel_maintenance_pause(id)
  } catch (error) {
    db_message.error(error.response?.data?.error || '取消暂停失败，请重试')
    void get_running()
  } finally {
    cancelling_pause.value = false
  }
}
const mobile = inject('mobile')
const chat_panel_visible = inject('chat_panel_visible', ref(false))
const windowMinimized = inject(windowMinimizedKey, ref(false))
const log_view_menu = inject(logViewMenuKey, null)
const resizer_height = computed(() => (mobile.value ? 24 : RESIZER_HEIGHT))
const railLogMinHeightPercent = `${RAIL_LOG_MIN_SHARE * 100}%`
const route = inject(routeLocationKey, null)
const router = inject(routerKey, null)

const auto_scroll = ref(true)
const log_concise = ref(localStorage.getItem('log_detail_mode') === 'concise')
watch(log_concise, (enabled) => {
  localStorage.setItem('log_detail_mode', enabled ? 'concise' : 'detailed')
})
const sc_preview = ref(true)
const sc_blob = ref('')
const has_screenshot = computed(() => sc_preview.value && Boolean(sc_blob.value))
const show_task_table = ref(localStorage.getItem('log_show_task_table') !== 'false')
const show_daily_tasks = ref(localStorage.getItem('log_show_daily_tasks') !== 'false')
watch(
  show_daily_tasks,
  (visible) => localStorage.setItem('log_show_daily_tasks', String(visible)),
  {
    flush: 'sync'
  }
)
const task_table_visible = computed(() => show_task_table.value && task_list.value.length > 0)
const screenshot_entry = use_panel_entry(has_screenshot)
const queue_entry = use_panel_entry(task_table_visible)
const plan_condition_visible = computed(
  () => show_task_table.value && plan_condition.value.length > 0
)
const daily_overview = shallowRef({ items: [], gameDay: null })
const log_has_content = computed(
  () =>
    running.value ||
    waiting.value ||
    log_lines.value.length > 0 ||
    has_screenshot.value ||
    task_table_visible.value ||
    plan_condition_visible.value ||
    daily_overview.value.items.length > 0
)
const log_ready = computed(() => Boolean(status_ready?.value && log_history_ready?.value))
// 未开始：页面已读到运行状态和日志历史，且没有运行，也没有日志、截图、任务列表、副表或今日任务
// 可以显示。此时操作按钮移到页面底部居中，日志区和右下角的显示选项隐去。
const log_idle = computed(() => log_ready.value && !log_has_content.value)
// 加载中：首次打开时运行状态和日志历史还没读到，也没有其他内容可以显示，页面还不能确定用哪种布局。
// 此时背景、日志区和按钮都先隐去，页面保持空白，不画并不存在的日志行；确定后各部分在最终位置淡入。
// 最多等待 LOG_STARTUP_WAIT，仍读不到时按有内容的布局显示，让按钮可用。结束后不再回到加载中。
const LOG_STARTUP_WAIT = 3000
const log_startup_settled = ref(false)
const log_pending = computed(
  () => !log_startup_settled.value && !log_ready.value && !log_has_content.value
)
let log_startup_timer
function settle_log_startup() {
  log_startup_settled.value = true
  clearTimeout(log_startup_timer)
  log_startup_timer = undefined
}
watch(
  log_pending,
  (pending) => {
    if (!pending) settle_log_startup()
  },
  { immediate: true, flush: 'sync' }
)
const log_layout = ref(null)
const action_bar = ref(null)
const action_group = ref(null)
const IDLE_MOTION = { duration: 560, easing: 'cubic-bezier(0.22, 1, 0.36, 1)' }
let idle_motion
// 进出未开始状态时按钮组换了位置：先记下旧位置，布局更新后从旧位置平移到新位置。
// 上一段动画还没播完时，从它当前所在的位置接着移动。显示选项隐去时一并收起窄屏的弹出层。
// 刚结束加载中或启动画面还在时按钮组此前是隐藏的，直接在新位置淡入，不做平移。
watch([log_idle, log_pending], ([idle], [, was_pending]) => {
  if (idle) show_view_controls.value = false
  const element = action_group.value
  if (
    was_pending ||
    !bootRevealed.value ||
    !element?.animate ||
    document.hidden ||
    reduced_log_motion()
  )
    return
  const before = element.getBoundingClientRect()
  idle_motion?.cancel()
  idle_motion = undefined
  nextTick(() => {
    if (action_group.value !== element) return
    const after = element.getBoundingClientRect()
    const zoom = logLayoutZoom(element)
    const dx = (before.left + before.width / 2 - after.left - after.width / 2) / zoom
    const dy = (before.top + before.height / 2 - after.top - after.height / 2) / zoom
    if (Math.abs(dx) < 1 && Math.abs(dy) < 1) return
    idle_motion = element.animate(
      [{ transform: `translate(${dx}px, ${dy}px)` }, { transform: 'none' }],
      IDLE_MOTION
    )
  })
})
const show_view_controls = ref(false)
function dismiss_view_controls(event) {
  show_view_controls.value = false
  if (event.type === 'touchend') event.preventDefault()
}
const toolbar_id = useId()
const operator_hint = ref(null)
function operator_hint_name(name) {
  return !name || name === '_'
    ? 'Empty（留空）'
    : ({ Current: 'Current（保留当前干员）', Free: 'Free（自动选择干员）' }[name] ?? name)
}
function show_operator_hint(name, event) {
  const bounds = event.currentTarget.getBoundingClientRect()
  operator_hint.value = {
    name: operator_hint_name(name),
    x: (bounds.left + bounds.right) / 2,
    y: bounds.top - 4
  }
}
const task_queue_elements = ref([])
const task_queue = computed(() => task_queue_elements.value[0])
const layout_preference = { ...workspace.layout }
let layoutObserver
let restoring_log_layout = false
let cancel_layout_resize
let screenshot_aspect = workspace.screenshot?.aspect || 16 / 9
let mobile_screenshot_height = workspace.mobileScreenshotHeight
let railWidthReveal
let queueRevealAnimations = []
const STARTUP_REVEAL = { duration: 240, easing: 'cubic-bezier(0.2, 0.8, 0.2, 1)' }
const startupReveal = `${STARTUP_REVEAL.duration}ms ${STARTUP_REVEAL.easing}`
let log_view_transition
const pending_log_view_updates = new Map()
let animate_next_screenshot = false
let skip_next_daily_motion = false

function reduced_log_motion() {
  return globalThis.matchMedia?.('(prefers-reduced-motion: reduce)').matches
}

function use_panel_entry(visible) {
  const motion = ref('')
  let shown = false
  watch(
    [visible, startup_reveal, page_visible],
    ([present, firstVisit, active]) => {
      if (!present || !firstVisit || !active) {
        motion.value = ''
      } else if (!shown) {
        shown = true
        motion.value = reduced_log_motion() ? 'fade' : mobile.value ? '' : 'expand'
      }
    },
    { immediate: true, flush: 'sync' }
  )
  return motion
}

function cancel_log_entry_animations() {
  railWidthReveal?.cancel()
  railWidthReveal = undefined
  idle_motion?.cancel()
  idle_motion = undefined
  for (const animation of queueRevealAnimations) animation?.cancel()
  queueRevealAnimations = []
}

function schedule_log_view_update(key, update, toggle = false) {
  if (!log_view_transition) {
    update(false)
  } else if (!toggle || !pending_log_view_updates.delete(key)) {
    pending_log_view_updates.set(key, update)
  }
}

function drain_log_view_updates(immediate) {
  for (const [key, update] of pending_log_view_updates) {
    if (log_view_transition) break
    pending_log_view_updates.delete(key)
    update(immediate)
  }
}

function finish_log_view_transition() {
  if (log_view_transition) {
    const { transition, commit } = log_view_transition
    log_view_transition = undefined
    transition.skipTransition()
    void commit()
  }
  drain_log_view_updates(true)
}

watch(
  chat_panel_visible,
  (visible) => {
    if (visible && log_view_transition?.target === document) finish_log_view_transition()
  },
  { flush: 'sync' }
)

function transition_log_view(update, { panel, closing = false, immediate = false } = {}) {
  const pane = log_layout.value
  const target = !panel && pane?.startViewTransition ? pane : document
  const reduced = reduced_log_motion()
  if (
    immediate ||
    !pane ||
    !target.startViewTransition ||
    document.hidden ||
    (target === document && chat_panel_visible.value) ||
    (reduced && (!panel || panel === 'daily')) ||
    !globalThis.CSS?.supports('selector(:active-view-transition-type(mower-log))')
  ) {
    update()
    return
  }

  let committed = false
  function commit() {
    if (committed || log_layout.value !== pane) return
    committed = true
    update()
    return nextTick(apply_log_layout)
  }

  try {
    const types = ['mower-log']
    if (panel && !reduced) {
      types.push('mower-log-layout')
      if (panel === 'daily') {
        types.push('mower-log-daily')
      } else {
        const changesRail =
          panel === 'screenshot'
            ? !task_table_visible.value
            : !has_screenshot.value && task_list.value.length > 0
        if (split_layout.value && changesRail) types.push('mower-log-rail')
      }
      if (closing) types.push('mower-log-collapse')
    }
    const transition = target.startViewTransition({ update: commit, types })
    log_view_transition = { transition, commit, target }
    void transition.ready.catch(() => {})
    const release = () => {
      if (log_view_transition?.transition !== transition) return
      log_view_transition = undefined
      drain_log_view_updates(false)
    }
    void transition.finished.then(release, release)
    return transition.updateCallbackDone.catch(() => {})
  } catch {
    return commit()
  }
}

const rail_layout = ref(workspace.wideLayout && !mobile.value)
const saved_layout = computed(() => parseRunningLogLayout(runningLogLayout.value))
const single_layout = computed(() => saved_layout.value.mode === 'single')
const split_layout = computed(() => rail_layout.value && !mobile.value && !single_layout.value)
const uses_saved_order = computed(() => single_layout.value || split_layout.value)
const log_column_on_right = computed(() => saved_layout.value.right.includes('log'))
const screenshot_column_on_left = computed(() => saved_layout.value.left.includes('screenshot'))
const daily_in_log = computed(() => {
  if (!split_layout.value) return false
  const logColumn = log_column_on_right.value ? saved_layout.value.right : saved_layout.value.left
  return logColumn[logColumn.indexOf('log') - 1] === 'daily'
})
const rail_mode = computed(() => {
  if (!split_layout.value) return false
  const present = {
    log: true,
    screenshot: has_screenshot.value,
    tasks: task_table_visible.value || plan_condition_visible.value,
    daily: !daily_in_log.value && daily_overview.value.items.length > 0
  }
  return [saved_layout.value.left, saved_layout.value.right].every((column) =>
    column.some((module) => present[module])
  )
})
const layout_columns = computed(() => {
  if (split_layout.value) return [saved_layout.value.left, saved_layout.value.right]
  if (single_layout.value) return [saved_layout.value.single]
  return [['screenshot', 'tasks', 'log']]
})

function screenshot_handle_on_top(column) {
  const tasks = column.indexOf('tasks')
  return (
    tasks >= 0 &&
    tasks < column.indexOf('screenshot') &&
    (task_table_visible.value || plan_condition_visible.value)
  )
}

const rail_entry = use_panel_entry(rail_mode)
const log_entry = use_panel_entry(computed(() => log_lines.value.length > 0))

function apply_rail_layout(container) {
  const zoom = logLayoutZoom(container)
  const paneHeight = container.getBoundingClientRect().height / zoom
  const { width, height } = fitRailLayout(
    layout_preference.rail_width,
    layout_preference.screenshot_height ?? 270,
    container.offsetWidth,
    paneHeight,
    screenshot_aspect
  )
  container.style.setProperty('--log-rail-w', `${width}px`)
  if (has_screenshot.value) {
    container.style.setProperty(
      '--log-sc-h',
      `${reserve_rail_screenshot_space(container, height, paneHeight, zoom)}px`
    )
  } else container.style.removeProperty('--log-sc-h')
  container.style.removeProperty('--log-task-h')
}

function reserve_rail_screenshot_space(container, height, paneHeight, zoom) {
  const column = container.querySelector('.log-column--with-screenshot')
  if (!column) return height
  const fixedHeight = plan_condition_height(column, zoom) + standalone_daily_height(column, zoom)
  if (!fixedHeight) return height
  const logHeight =
    screenshot_column_on_left.value !== log_column_on_right.value
      ? paneHeight * RAIL_LOG_MIN_SHARE
      : 0
  const availableHeight = Math.floor(paneHeight - fixedHeight - logHeight - RESIZER_HEIGHT)
  return Math.min(height, Math.max(PANE_MIN_HEIGHT, availableHeight))
}

function plan_condition_height(container, zoom) {
  return (container.querySelector('.plan-condition')?.getBoundingClientRect().height ?? 0) / zoom
}

function standalone_daily_height(container, zoom) {
  return (container.querySelector('.log-daily-module')?.getBoundingClientRect().height ?? 0) / zoom
}

// 上下排列时截图按当前宽度等比显示的高度；宽度未知时返回 0。
function stacked_screenshot_fit(container) {
  const width = mobile.value
    ? container.clientWidth
    : Math.min(container.clientWidth, STACKED_SCREENSHOT_MAX_WIDTH)
  return width > 0 ? Math.round(width / screenshot_aspect) : 0
}

function fit_mobile_screenshot(fit, availableHeight) {
  const taskHeight = task_table_visible.value ? PANE_MIN_HEIGHT + resizer_height.value : 0
  return Math.min(fit, Math.max(PANE_MIN_HEIGHT, Math.floor(availableHeight - taskHeight)))
}

function clamp_stacked_screenshot(value, paneHeight, bottomReserve, fit) {
  const bounded = clampScreenshotHeight(
    value,
    paneHeight,
    bottomReserve,
    fit || Infinity,
    resizer_height.value
  )
  const minimum = Math.min(PANE_MIN_HEIGHT, fit || Infinity)
  return uses_saved_order.value ? Math.max(minimum, bounded) : bounded
}

function clamp_stacked_task(value, availableHeight, bottomReserve) {
  const height = clampTaskHeight(value, availableHeight, bottomReserve)
  return uses_saved_order.value ? Math.max(PANE_MIN_HEIGHT, height) : height
}

function apply_log_layout() {
  const container = log_layout.value
  if (!container) return
  container.style.setProperty('--log-sc-aspect', String(screenshot_aspect))
  rail_layout.value = !mobile.value && container.offsetWidth >= RAIL_LAYOUT_MIN_WIDTH
  if (rail_mode.value) return apply_rail_layout(container)
  container.style.removeProperty('--log-rail-w')
  const bounds = container.getBoundingClientRect()
  const zoom = logLayoutZoom(container)
  const paneHeight = bounds.height / zoom
  const logHeight = logMinHeight(paneHeight)
  const bottomReserve = logHeight + resizer_height.value
  const fixedHeight =
    plan_condition_height(container, zoom) + standalone_daily_height(container, zoom)
  container.style.setProperty('--log-min-h', `${logHeight}px`)
  let screenshotTrack = 0
  if (has_screenshot.value) {
    const fit = stacked_screenshot_fit(container)
    const fitMobile = mobile.value && mobile_screenshot_height === null && fit > 0
    const preferred = mobile.value
      ? (mobile_screenshot_height ?? 270)
      : (layout_preference.screenshot_height ?? 270)
    const height = fitMobile
      ? fit_mobile_screenshot(fit, paneHeight - bottomReserve - fixedHeight)
      : clamp_stacked_screenshot(preferred, paneHeight, bottomReserve + fixedHeight, fit)
    screenshotTrack = height + resizer_height.value
    container.style.setProperty('--log-sc-h', `${height}px`)
  } else {
    container.style.removeProperty('--log-sc-h')
  }

  if (layout_preference.task_height === null) {
    container.style.removeProperty('--log-task-h')
    return
  }
  const task = container.querySelector('.task-table-scroll')?.getBoundingClientRect()
  if (!task) {
    container.style.removeProperty('--log-task-h')
    return
  }
  // Use the final screenshot track while it is opening.
  const screenshotEntering = container
    .getAnimations?.()
    .some(
      (animation) =>
        animation.animationName?.startsWith('reveal-log-screenshot') &&
        animation.playState === 'running'
    )
  const scrollOffset = uses_saved_order.value ? 0 : (container.scrollTop ?? 0)
  const availableHeight =
    uses_saved_order.value || (screenshotTrack && screenshotEntering)
      ? paneHeight + scrollOffset - screenshotTrack - fixedHeight
      : (bounds.bottom - task.top) / zoom
  const height = clamp_stacked_task(layout_preference.task_height, availableHeight, bottomReserve)
  container.style.setProperty('--log-task-h', `${height}px`)
}

async function restore_log_layout() {
  restoring_log_layout = true
  try {
    const { data } = await axios.get(`${import.meta.env.VITE_HTTP_URL}/ui-state/log-layout`)
    layout_preference.screenshot_height ??= data?.screenshot_height ?? null
    layout_preference.task_height ??= data?.task_height ?? null
    layout_preference.rail_width ??= data?.rail_width ?? null
  } catch {
    // Keep the default layout when saved preferences are unavailable.
  } finally {
    restoring_log_layout = false
  }
  await nextTick()
  apply_log_layout()
}

function listen_for_layout_resize(onMove, save) {
  cancel_layout_resize?.()
  const cancel = () => {
    document.removeEventListener('pointermove', onMove)
    document.removeEventListener('pointerup', onUp)
    document.removeEventListener('pointercancel', cancel)
    cancel_layout_resize = undefined
  }
  const onUp = () => {
    cancel()
    save()
  }
  cancel_layout_resize = cancel
  document.addEventListener('pointermove', onMove)
  document.addEventListener('pointerup', onUp)
  document.addEventListener('pointercancel', cancel)
}

function resize_log_pane(event, pane, fromTop = false) {
  event.preventDefault()
  const container = log_layout.value
  if (!container) return
  railWidthReveal?.cancel()
  const selector = pane === 'screenshot' ? '.log-screenshot' : '.task-table-scroll'
  const initialBounds = container.querySelector(selector)?.getBoundingClientRect()
  if (!initialBounds) return
  const initialHeight = fromTop
    ? initialBounds.height
    : event.currentTarget.getBoundingClientRect().top - initialBounds.top
  const initialRailWidth =
    pane === 'screenshot' && rail_mode.value
      ? fitRailLayout(
          layout_preference.rail_width,
          layout_preference.screenshot_height ?? 270,
          container.offsetWidth,
          container.getBoundingClientRect().height / logLayoutZoom(container),
          screenshot_aspect
        ).width
      : null
  const direction = fromTop ? -1 : 1
  const variable = pane === 'screenshot' ? '--log-sc-h' : '--log-task-h'
  const stateKey = pane === 'screenshot' ? 'screenshot_height' : 'task_height'
  let savedSize = null
  let savedRailWidth = null
  const onMove = (moveEvent) => {
    const bounds = container.getBoundingClientRect()
    const zoom = logLayoutZoom(container)
    const paneHeight = bounds.height / zoom
    const bottomReserve = logMinHeight(paneHeight) + resizer_height.value
    const delta = (direction * (moveEvent.clientY - event.clientY)) / zoom
    const dragged = initialHeight / zoom + delta
    let size
    if (pane === 'screenshot') {
      if (rail_mode.value) {
        const fitted = fitRailLayout(
          initialRailWidth + delta * screenshot_aspect,
          dragged,
          container.offsetWidth,
          paneHeight,
          screenshot_aspect
        )
        if (restoring_log_layout || layout_preference.rail_width !== null) {
          savedRailWidth = fitted.width
          layout_preference.rail_width = fitted.width
        }
        size = Math.min(
          SCREENSHOT_MAX_HEIGHT,
          Math.max(PANE_MIN_HEIGHT, Math.round(fitted.width / screenshot_aspect))
        )
      } else {
        size = clamp_stacked_screenshot(
          dragged,
          paneHeight,
          bottomReserve +
            plan_condition_height(container, zoom) +
            standalone_daily_height(container, zoom),
          stacked_screenshot_fit(container)
        )
      }
    } else {
      const task = container.querySelector('.task-table-scroll')?.getBoundingClientRect()
      if (!task) return
      const screenshot = container.querySelector('.log-screenshot')?.getBoundingClientRect()
      const availableHeight = uses_saved_order.value
        ? paneHeight -
          plan_condition_height(container, zoom) -
          standalone_daily_height(container, zoom) -
          (screenshot ? screenshot.height / zoom + resizer_height.value : 0)
        : (bounds.bottom - task.top) / zoom
      size = clamp_stacked_task(dragged, availableHeight, bottomReserve)
    }
    savedSize = size
    if (pane === 'screenshot' && mobile.value) mobile_screenshot_height = size
    layout_preference[stateKey] = size
    if (rail_mode.value) apply_rail_layout(container)
    else container.style.setProperty(variable, `${size}px`)
  }
  listen_for_layout_resize(onMove, () => {
    if (savedSize === null) return
    axios
      .post(`${import.meta.env.VITE_HTTP_URL}/ui-state/log-layout`, {
        [stateKey]: savedSize,
        ...(savedRailWidth !== null ? { rail_width: savedRailWidth } : {})
      })
      .catch(() => {})
  })
}

// 拖动两栏之间的分隔条可调整截图所在栏的宽度。
function resize_rail_column(event) {
  event.preventDefault()
  const container = log_layout.value
  if (!container) return
  railWidthReveal?.cancel()
  const handle = event.currentTarget.getBoundingClientRect()
  const grabOffset = event.clientX - (handle.left + handle.width / 2)
  let savedWidth = null
  const onMove = (moveEvent) => {
    const bounds = container.getBoundingClientRect()
    const paneWidth = container.offsetWidth
    if (!bounds.width || !paneWidth) return
    const logRailMinWidth = Math.max(RAIL_LOG_MIN_WIDTH, Math.round(paneWidth * 0.4))
    const maxRailWidth = Math.min(RAIL_MAX_WIDTH, paneWidth - logRailMinWidth - RAIL_GAP)
    const x = moveEvent.clientX - grabOffset
    const distance = screenshot_column_on_left.value ? x - bounds.left : bounds.right - x
    const dragged = (distance * paneWidth) / bounds.width - RAIL_GAP / 2
    const width = Math.max(RAIL_MIN_WIDTH, Math.min(maxRailWidth, Math.round(dragged)))
    if (width <= 0) return
    savedWidth = width
    layout_preference.rail_width = width
    apply_rail_layout(container)
  }
  listen_for_layout_resize(onMove, () => {
    if (savedWidth === null) return
    axios
      .post(`${import.meta.env.VITE_HTTP_URL}/ui-state/log-layout`, { rail_width: savedWidth })
      .catch(() => {})
  })
}

let latest_screenshot_url = ''
const screenshotPreview = createScreenshotPreview({
  getCachedSnapshot: () => workspace.screenshot,
  cacheSnapshot: (snapshot) => {
    workspace.screenshot = snapshot
  },
  fetchSnapshot: (options) =>
    axios.get(`${import.meta.env.VITE_HTTP_URL}/screenshot/latest`, options),
  onChange: (url, aspect) => {
    if (aspect) screenshot_aspect = aspect
    latest_screenshot_url = url
    if (!url) {
      pending_log_view_updates.delete('screenshot-frame')
      sc_blob.value = ''
    } else if (animate_next_screenshot || (log_view_transition && !sc_blob.value)) {
      schedule_log_view_update('screenshot-frame', (immediate) => {
        animate_next_screenshot = false
        if (!sc_preview.value || document.hidden || !latest_screenshot_url) return
        const update = () => {
          if (sc_preview.value && !document.hidden) sc_blob.value = latest_screenshot_url
        }
        if (sc_blob.value) update()
        else if (!pending_log_view_updates.has('screenshot-toggle'))
          transition_log_view(update, { panel: 'screenshot', immediate })
      })
    } else {
      sc_blob.value = url
    }
  }
})

function updateScreenshotPreview() {
  if (!sc_preview.value || document.hidden) screenshotPreview.stop()
  else if (windowMinimized.value) screenshotPreview.pause()
  else screenshotPreview.start()
}

watch(windowMinimized, updateScreenshotPreview)

watch(
  sc_preview,
  (enabled) => {
    localStorage.setItem('sc_preview', JSON.stringify(enabled))
    if (!enabled) workspace.screenshot = null
    updateScreenshotPreview()
    nextTick(apply_log_layout)
  },
  { flush: 'sync' }
)

watch(sc_blob, (url, previous) => {
  if (!url) railWidthReveal?.cancel()
  const container = log_layout.value
  const oldWidth =
    screenshot_entry.value === 'expand' && url && !previous && rail_mode.value && container?.animate
      ? globalThis.getComputedStyle?.(container).getPropertyValue('--log-rail-track').trim()
      : null
  nextTick(() => {
    apply_log_layout()
    if (
      !oldWidth ||
      log_layout.value !== container ||
      screenshot_entry.value !== 'expand' ||
      !rail_mode.value ||
      reduced_log_motion()
    )
      return
    const width = container.style.getPropertyValue('--log-rail-w')
    if (width === oldWidth) return
    railWidthReveal?.cancel()
    railWidthReveal = container.animate(
      [{ '--log-rail-track': oldWidth }, { '--log-rail-track': width }],
      STARTUP_REVEAL
    )
  })
})

watch(
  plan_condition,
  () => {
    nextTick(apply_log_layout)
  },
  { deep: true }
)

watch(
  task_list,
  () => {
    operator_hint.value = null
    nextTick(apply_log_layout)
  },
  { deep: true }
)
watch(
  show_task_table,
  (visible) => {
    if (!visible) {
      operator_hint.value = null
      task_date_hint.value = null
    }
    nextTick(apply_log_layout)
  },
  { flush: 'sync' }
)
watch([rail_mode, runningLogLayout], () => {
  cancel_layout_resize?.()
  nextTick(apply_log_layout)
})
watch(
  task_queue,
  (table) => {
    if (!table) return
    nextTick(() => {
      if (task_queue.value !== table) return
      apply_log_layout()
      if (
        queue_entry.value !== 'expand' ||
        mobile.value ||
        !table.animate ||
        rail_mode.value ||
        reduced_log_motion()
      )
        return
      const height = table.getBoundingClientRect().height / logLayoutZoom(table)
      if (!height) return
      const handle = log_layout.value?.querySelector('.log-resizer-task')
      queueRevealAnimations = [
        table.animate([{ height: '0px' }, { height: `${height}px` }], STARTUP_REVEAL),
        handle?.animate?.([{ height: '0px' }, { height: `${RESIZER_HEIGHT}px` }], STARTUP_REVEAL)
      ]
    })
  },
  { flush: 'post' }
)
watch(mobile, () => {
  show_view_controls.value = false
  nextTick(apply_log_layout)
})

workspace.restoreDailyStatus()
const { dailyStatus: daily_status } = storeToRefs(workspace)
const daily_status_loading = ref(false)
const daily_view_selected = ref(workspace.dailyView)
const daily_toggle_available = computed(
  () =>
    show_daily_tasks.value &&
    running.value &&
    !uses_saved_order.value &&
    hasDailyStatusTasks(config_store)
)
const daily_view_visible = computed(() => daily_toggle_available.value && daily_view_selected.value)
const daily_slot = computed(() => (daily_view_visible.value ? 'alternate' : 'header'))
const daily_status_enabled = computed(
  () =>
    show_daily_tasks.value && running.value && (uses_saved_order.value || daily_view_visible.value)
)
watch(daily_toggle_available, (available) => {
  if (!available) daily_view_selected.value = false
})
const daily_items = computed(() =>
  daily_status_enabled.value && daily_status.value?.source === 'live'
    ? getDailyStatusItems(config_store, daily_status.value.records ?? {})
    : []
)
watch(
  [uses_saved_order, daily_items],
  ([wide], [wasWide]) => {
    const update = () => {
      daily_overview.value = {
        items: uses_saved_order.value ? daily_items.value : [],
        gameDay: daily_status.value?.game_day
      }
    }
    if (wide && wasWide && !skip_next_daily_motion) {
      schedule_log_view_update('daily-overview', (immediate) => {
        const visible = daily_items.value.length > 0
        if (visible === daily_overview.value.items.length > 0) update()
        else if (!visible || !pending_log_view_updates.has('daily-tasks-toggle'))
          transition_log_view(update, { panel: 'daily', closing: !visible, immediate })
      })
    } else {
      pending_log_view_updates.delete('daily-overview')
      update()
    }
  },
  { immediate: true }
)
const displayed_daily_items = computed(() =>
  daily_view_visible.value ? daily_items.value : daily_overview.value.items
)
const displayed_daily_game_day = computed(() =>
  daily_view_visible.value ? daily_status.value?.game_day : daily_overview.value.gameDay
)
watch(
  () => daily_overview.value.items.length,
  () => nextTick(apply_log_layout)
)
// 日志上方的日期取最新一条日志行的日期，而不是游戏日。
const log_date = computed(() => latestLogDate(log_lines.value))
let dailyStatusTimer
let dailyStatusExpiryTimer
let dailyStatusController
function schedule_daily_status_expiry() {
  clearTimeout(dailyStatusExpiryTimer)
  const now = Date.now()
  const expiry = dailyStatusExpiry(daily_status.value, now)
  if (expiry === null) {
    daily_status.value = null
    return
  }
  dailyStatusExpiryTimer = setTimeout(schedule_daily_status_expiry, expiry - now)
}
async function refresh_daily_status() {
  if (!daily_status_enabled.value || document.hidden) return
  schedule_daily_status_expiry()
  dailyStatusController?.abort()
  const controller = new AbortController()
  dailyStatusController = controller
  daily_status_loading.value = true
  try {
    const { data } = await axios.get(`${import.meta.env.VITE_HTTP_URL}/daily-status`, {
      signal: controller.signal,
      timeout: 10000
    })
    if (controller.signal.aborted) return
    daily_status.value = dailyStatusExpiry(data) === null ? null : data
  } catch {
    if (!controller.signal.aborted) daily_status.value = null
  } finally {
    if (dailyStatusController === controller) {
      schedule_daily_status_expiry()
      dailyStatusController = undefined
      daily_status_loading.value = false
      if (skip_next_daily_motion) {
        nextTick(() => {
          if (!document.hidden) skip_next_daily_motion = false
        })
      }
    }
  }
}
function stop_daily_status() {
  clearInterval(dailyStatusTimer)
  clearTimeout(dailyStatusExpiryTimer)
  dailyStatusTimer = undefined
  dailyStatusController?.abort()
  dailyStatusController = undefined
  daily_status_loading.value = false
}
function schedule_daily_status() {
  stop_daily_status()
  if (!daily_status_enabled.value || document.hidden) return
  void refresh_daily_status()
  dailyStatusTimer = setInterval(refresh_daily_status, 30000)
}
watch(daily_status_enabled, (enabled) => {
  if (!enabled) daily_status.value = null
  schedule_daily_status()
})
watch(worker_status, () => void refresh_daily_status())

let runningTimer
function refresh_visible_status() {
  const day = browser_calendar_day()
  if (day !== task_calendar_day.value) task_date_hint.value = null
  task_calendar_day.value = day
  void get_running()
}

function updatePageVisibility(event) {
  if (event && document.hidden) {
    startup_reveal.value = false
    animate_next_screenshot = false
    skip_next_daily_motion = true
    cancel_log_entry_animations()
    finish_log_view_transition()
  }
  page_visible.value = !document.hidden
  updateScreenshotPreview()
  clearInterval(runningTimer)
  schedule_daily_status()
  if (document.hidden) {
    task_date_hint.value = null
    stop_task_polling()
    return
  }
  start_task_polling()
  refresh_visible_status()
  runningTimer = setInterval(refresh_visible_status, 5000)
}

onMounted(() => {
  workspace.visited = true
  if (!log_startup_settled.value)
    log_startup_timer = setTimeout(settle_log_startup, LOG_STARTUP_WAIT)
  void logBackground.load()
  const savedPreviewState = localStorage.getItem('sc_preview')
  if (savedPreviewState !== null) {
    sc_preview.value = JSON.parse(savedPreviewState)
  }
  document.addEventListener('visibilitychange', updatePageVisibility)
  updatePageVisibility()
  apply_log_layout()
  layoutObserver = new ResizeObserver(apply_log_layout)
  if (log_layout.value) layoutObserver.observe(log_layout.value, { box: 'border-box' })
  if (action_bar.value) layoutObserver.observe(action_bar.value)
  restore_log_layout()
  db_load_stats()
})

onBeforeUnmount(finish_log_view_transition)
onUnmounted(() => {
  workspace.layout = { ...layout_preference }
  workspace.wideLayout = rail_layout.value
  workspace.mobileScreenshotHeight = mobile_screenshot_height
  workspace.dailyView = daily_view_visible.value
  if (!daily_status_enabled.value) daily_status.value = null
  task_dialog_active = false
  clearTimeout(log_startup_timer)
  release_log_boot()
  cancel_layout_resize?.()
  cancel_log_entry_animations()
  stop_task_polling()
  clearInterval(runningTimer)
  stop_daily_status()
  document.removeEventListener('visibilitychange', updatePageVisibility)
  layoutObserver?.disconnect()
  screenshotPreview.stop()
})

async function start_refusal_message() {
  if (mower_store.updates_enabled === true) {
    const update = await axios
      .get(`${import.meta.env.VITE_HTTP_URL}/software-update/status`, { timeout: 3000 })
      .catch(() => null)
    if (update?.data?.status === 'running') {
      return '未接受启动请求。Mower 正在更新，请在更新完成并重新连接后检查运行状态。'
    }
  }
  return '未接受启动请求，请检查运行状态后重试。'
}

async function start(value = '0') {
  if (pending_start.value || waiting.value || running.value) return
  const request = Symbol('start')
  pending_start.value = request
  let message
  try {
    const { data } = await axios.get(`${import.meta.env.VITE_HTTP_URL}/start/${value}`, {
      timeout: 30000
    })
    if (pending_start.value !== request) return
    if (data === false || data === 'false') {
      message = await start_refusal_message()
    } else if (data !== true && data !== 'true') {
      message = '无法确认启动结果，请检查运行状态。'
    }
  } catch {
    message = '无法确认启动结果，请检查连接和运行状态。'
  }
  if (pending_start.value !== request) return
  pending_start.value = null
  if (message) {
    db_message.error(message)
    // 请求可能已生效但响应丢失。只读取状态，避免重复启动。
    void get_running().catch(() => {})
  } else if (!running.value) {
    clear_legacy_logs()
    running.value = true
    get_tasks()
  }
}

async function stop() {
  if (waiting.value) return
  waiting.value = true
  try {
    const { data } = await axios.get(`${import.meta.env.VITE_HTTP_URL}/stop`, { timeout: 30000 })
    if (data === true || data === 'true') running.value = false
    else db_message.error('任务尚未停止，请稍后重试')
  } catch (error) {
    db_message.error(error.response?.data?.error || '无法确认任务已停止，请检查运行状态后重试')
  } finally {
    waiting.value = false
  }
}

import StopIcon from '@vicons/ionicons5/es/StopCircleOutline'
import PlayIcon from '@vicons/ionicons5/es/PlayOutline'
import AddIcon from '@vicons/ionicons5/es/AddCircleOutline'
import LayersOutlineIcon from '@vicons/ionicons5/es/LayersOutline'
import ScreenshotIcon from '@vicons/tabler/es/Photo'
import FollowLogIcon from '@/components/FollowLogIcon.vue'
import DetailedLogIcon from '@vicons/tabler/es/ListDetails'
import ConciseLogIcon from '@vicons/tabler/es/List'
import TaskListIcon from '@vicons/tabler/es/ListNumbers'
import DailyTasksIcon from '@vicons/tabler/es/ListCheck'
import MoreIcon from '@vicons/tabler/es/Dots'
import DailyViewSwitchIcon from '@vicons/ionicons5/es/SwapHorizontalOutline'
import HistoryIcon from '@vicons/ionicons5/es/TimeOutline'

const log_view_options = [
  {
    className: 'log-detail-mode-toggle',
    label: '简洁日志',
    state: log_concise,
    icon: DetailedLogIcon,
    activeIcon: ConciseLogIcon,
    enableTitle: '切换到简洁日志',
    disableTitle: '切换到详细日志'
  },
  {
    className: 'task-table-toggle',
    label: '任务列表',
    state: show_task_table,
    icon: TaskListIcon,
    enableTitle: '显示任务列表',
    disableTitle: '隐藏任务列表'
  },
  {
    className: 'daily-tasks-toggle',
    label: '今日任务',
    state: show_daily_tasks,
    icon: DailyTasksIcon,
    enableTitle: '显示今日任务',
    disableTitle: '隐藏今日任务'
  },
  {
    className: 'screenshot-toggle',
    label: '预览截图',
    state: sc_preview,
    icon: ScreenshotIcon,
    enableTitle: '显示截图预览',
    disableTitle: '隐藏截图预览'
  },
  {
    className: 'scroll-toggle',
    label: '跟随最新日志',
    state: auto_scroll,
    icon: FollowLogIcon,
    enableTitle: '跟随最新日志',
    disableTitle: '停止跟随最新日志'
  }
]

function apply_log_view_toggle({ className, state }, immediate) {
  const enabled = !state.value
  const update = () => {
    if (className === 'screenshot-toggle' || className === 'task-table-toggle') {
      startup_reveal.value = false
      cancel_log_entry_animations()
    }
    state.value = enabled
    if (className === 'task-table-toggle')
      localStorage.setItem('log_show_task_table', String(enabled))
  }
  if (className === 'screenshot-toggle') {
    animate_next_screenshot = enabled && !immediate
    if (!enabled && has_screenshot.value)
      transition_log_view(update, { panel: 'screenshot', closing: true, immediate })
    else update()
  } else if (
    className === 'task-table-toggle' &&
    (task_list.value.length || plan_condition.value.length)
  ) {
    transition_log_view(update, { panel: 'queue', closing: !enabled, immediate })
  } else if (className === 'daily-tasks-toggle') {
    const wide = uses_saved_order.value
    const available = running.value && hasDailyStatusTasks(config_store)
    if (wide) skip_next_daily_motion = immediate
    if (!wide && available) transition_log_view(update, { immediate })
    else update()
  } else update()
}

function toggle_log_view(option) {
  const key = option.className
  if (['screenshot-toggle', 'task-table-toggle', 'daily-tasks-toggle'].includes(key)) {
    schedule_log_view_update(key, (immediate) => apply_log_view_toggle(option, immediate), true)
  } else {
    apply_log_view_toggle(option, false)
  }
}

const log_view_controller = {
  options: computed(() =>
    log_view_options.map(({ className, label, state }) => ({
      key: `log-view-${className}`,
      label,
      checked: state.value
    }))
  ),
  toggle(key) {
    const option = log_view_options.find(({ className }) => key === `log-view-${className}`)
    if (option) toggle_log_view(option)
  }
}

if (log_view_menu) {
  onMounted(() => (log_view_menu.value = log_view_controller))
  onBeforeUnmount(() => {
    if (log_view_menu.value === log_view_controller) log_view_menu.value = null
  })
}

function toggle_daily_view() {
  schedule_log_view_update(
    'daily-view',
    (immediate) => {
      if (daily_toggle_available.value) {
        transition_log_view(() => (daily_view_selected.value = !daily_view_selected.value), {
          immediate
        })
      }
    },
    true
  )
}

const show_task = ref(false)
const TaskDialog = shallowRef(null)
const task_dialog_loading = ref(false)
let task_dialog_active = true
async function openTaskDialog() {
  if (task_dialog_loading.value) return
  if (TaskDialog.value) {
    show_task.value = true
    return
  }
  task_dialog_loading.value = true
  try {
    const { default: component } = await import('@/components/TaskDialog.vue')
    if (!task_dialog_active) return
    TaskDialog.value = component
    show_task.value = true
  } catch {
    if (task_dialog_active) db_message.error('新增任务表单加载失败，请点击「新增任务」重试')
  } finally {
    if (task_dialog_active) task_dialog_loading.value = false
  }
}
const add_task = ref(true)
provide('show_task', show_task)
provide('add_task', add_task)
const { theme: themePreference } = storeToRefs(config_store)
const theme = useResolvedTheme(themePreference)
function revealTaskQueue() {
  finish_log_view_transition()
  show_task_table.value = true
  nextTick(() => {
    apply_log_layout()
    task_queue.value?.scrollIntoView?.({ block: 'nearest' })
  })
}
watch(
  () => route?.hash,
  (hash) => {
    // 旧版设置链接（#task-devices 等）落在首页时，转到任务配置或设置中的对应位置。
    const legacy =
      hash !== '#task-queue' && /^#(task|settings)-/.test(hash || '') && resolveLegacyHash(hash)
    if (legacy) router?.replace({ path: legacy.path, query: route?.query, hash: legacy.hash })
    else if (hash === '#task-queue') revealTaskQueue()
  },
  { immediate: true }
)

// 深色背景上的浅色立绘更显眼，透明度略低于浅色主题，避免干扰日志文字。
const bg_opacity = computed(() => {
  const opacity = theme.value === 'light' ? 0.2 : 0.16
  return mobile.value ? opacity * 0.6 : opacity
})
// 背景图下载解码完成、页面也确定布局、启动画面也已淡出后才显示。打开页面时背景还不能显示，
// 或本次运行首次进入运行日志页时，背景从透明较缓地淡入；淡入结束前不叠加透明度过渡。
const bg_ready = computed(() => logBackground.readyUrl === logBackground.url)
const bg_shown = computed(() => !log_pending.value && bg_ready.value && bootRevealed.value)
const bg_entering = ref(!bg_shown.value || (startup_reveal.value && !mobile.value))
function finish_bg_entry(event) {
  if (event.animationName.startsWith('log-bg-enter')) bg_entering.value = false
}
// 启动画面在运行日志确定布局、背景图解码完成之前不淡出；等待上限由启动画面统一控制。
// 淡出后背景和按钮才开始入场。
let release_boot = bootRevealed.value ? null : holdBoot('log')
function release_log_boot() {
  release_boot?.()
  release_boot = null
}
watch(
  [log_pending, bg_ready],
  ([pending, ready]) => {
    if (release_boot && !pending && ready) release_log_boot()
  },
  { immediate: true }
)

function stop_maa() {
  axios.get(`${import.meta.env.VITE_HTTP_URL}/stop-maa`)
}

const process_control = ref(null)
const round_stop_busy = ref(false)
async function toggle_round_stop() {
  if (round_stop_busy.value || waiting.value) return
  round_stop_busy.value = true
  try {
    await mower_store.set_stop_after_round(!stop_after_round.value)
  } catch (error) {
    db_message.error(error.response?.data?.error || '设置本轮结束后停止失败')
  } finally {
    round_stop_busy.value = false
  }
}
const stop_options = computed(() => [
  ...(maintenance_pause.value
    ? [{ label: '立即停止', key: 'immediate', disabled: waiting.value }]
    : []),
  {
    label: stop_after_round.value ? '取消本轮结束后停止' : '本轮结束后停止',
    key: 'after_round',
    disabled: round_stop_busy.value || waiting.value,
    props: tipProps('完成本轮操作，在正常休息前停止；已在正常休息时直接停止。')
  },
  {
    label: '停止MAA',
    key: 'maa'
  },
  {
    label: '应用排班',
    key: 'apply_schedule',
    disabled: !process_control.value?.canApplySchedule,
    props: tipProps('保存配置并停止当前任务，保留心情和位置，按当前排班重新生成任务。')
  },
  {
    label: '重启续接',
    key: 'restart_resume',
    disabled: !process_control.value?.canRunProcessAction,
    props: tipProps('保存配置并重启当前实例，保留原任务队列继续运行。')
  },
  ...(maintenance_pause.value
    ? []
    : [
        {
          label: '立即暂停',
          key: 'pause',
          disabled: pause_pending.value || waiting.value,
          props: tipProps(`直接暂停 ${defaultPause.duration_minutes} 分钟，不提前跑单或换人。`)
        }
      ])
])

function select_stop_action(key) {
  if (key === 'immediate') return stop()
  if (key === 'after_round') return toggle_round_stop()
  if (key === 'pause') return pause_now()
  if (key === 'maa') return stop_maa()
  if (key === 'apply_schedule') {
    if (process_control.value?.canApplySchedule) return process_control.value.applySchedule()
    return
  }
  if (!process_control.value?.canRunProcessAction) return
  if (key === 'restart_resume') return process_control.value.restartResume()
}
const start_options = [
  {
    label: '载入心情任务',
    key: '0',
    props: tipProps('继续上次任务：保留心情、位置和原任务队列。')
  },
  {
    label: '载入心情数据',
    key: '1',
    props: tipProps('按当前排班重排：保留心情、位置，清空旧任务后重新生成任务。修改排班后使用。')
  },
  {
    label: '缓存清零重启',
    key: '2',
    props: tipProps('重新读取现场：不使用旧运行缓存，重新读取心情和位置。')
  }
]

// --- 数据库管理：按类删除不需要的数据（只删行，绝不动表结构） ---
const db_groups = [
  {
    key: 'mastery',
    label: '自动专精',
    items: ['mastery_plan', 'mastery_route', 'mastery_notify']
  },
  {
    key: 'record',
    label: '运行数据',
    items: [
      'log',
      'agent_action',
      'operation_history',
      'trading_history',
      'inventory',
      'saved_state'
    ]
  }
]
const db_cat_labels = {
  mastery_plan: '专精计划',
  mastery_route: '专精路线配置',
  mastery_notify: '专精通知记录',
  log: '错误日志',
  agent_action: '干员心情记录',
  operation_history: '刷图记录',
  trading_history: '跑单记录',
  inventory: '仓库库存',
  saved_state: '运行缓存'
}
const db_stats = ref({})
const db_sel = ref({})
const db_dialog = useDialog()
const db_message = useMessage()
const show_db_admin = ref(false)
const db_maintenance = ref(null)
const db_limit = ref(null)
const db_busy = ref(false)
const db_loading = ref(false)
const db_error = ref('')
const db_result = ref('')
for (const g of db_groups) for (const k of g.items) db_sel.value[k] = false
const db_group = computed(() => {
  const out = {}
  for (const g of db_groups) {
    const vals = g.items.map((k) => db_sel.value[k])
    out[g.key] = {
      checked: vals.every(Boolean),
      indeterminate: vals.some(Boolean) && !vals.every(Boolean)
    }
  }
  return out
})
const db_all = computed(() => {
  const vals = Object.values(db_sel.value)
  return { checked: vals.every(Boolean), indeterminate: vals.some(Boolean) && !vals.every(Boolean) }
})
const db_any_selected = computed(() => Object.values(db_sel.value).some(Boolean))

async function db_load_stats() {
  if (db_loading.value) return
  db_loading.value = true
  db_error.value = ''
  try {
    const [counts, maintenance] = await Promise.all([
      axios.get(`${import.meta.env.VITE_HTTP_URL}/db-admin/stats`),
      axios.get(`${import.meta.env.VITE_HTTP_URL}/db-admin/maintenance`)
    ])
    db_stats.value = counts.data || {}
    db_maintenance.value = maintenance.data
    db_limit.value = maintenance.data.backup_limit_mib
  } catch (e) {
    db_maintenance.value = null
    db_error.value = `读取数据库信息失败：${e?.response?.data?.message || e.message || ''}`
  } finally {
    db_loading.value = false
  }
}
function db_format_size(bytes) {
  return `${(bytes / (1024 * 1024)).toFixed(2)} MiB`
}
async function db_maintain(operation) {
  if (db_busy.value || db_loading.value) return
  db_busy.value = true
  db_error.value = ''
  db_result.value = ''
  try {
    const base = `${import.meta.env.VITE_HTTP_URL}/db-admin`
    const options = { headers: { 'X-Mower-Settings': '1' } }
    const { data } =
      operation === 'compact'
        ? await axios.post(`${base}/compact`, {}, options)
        : await axios.put(`${base}/backup-limit`, { backup_limit_mib: db_limit.value }, options)
    db_maintenance.value = data
    db_limit.value = data.backup_limit_mib
    db_result.value =
      operation === 'compact'
        ? `整理完成：${db_format_size(data.before_bytes)} → ${db_format_size(data.after_bytes)}`
        : `备份大小上限已保存为 ${data.backup_limit_mib} MiB`
  } catch (e) {
    db_error.value = e?.response?.data?.message || e.message || '数据库维护失败，请重试'
  } finally {
    db_busy.value = false
  }
}
function db_toggle_panel() {
  show_view_controls.value = false
  show_db_admin.value = !show_db_admin.value
  if (show_db_admin.value) db_load_stats() // 打开时刷新条数
}
function db_toggle_group(gkey, value) {
  db_groups.find((g) => g.key === gkey).items.forEach((k) => (db_sel.value[k] = value))
}
function db_toggle_all(value) {
  Object.keys(db_sel.value).forEach((k) => (db_sel.value[k] = value))
}
function db_selected_keys() {
  return Object.keys(db_sel.value).filter((k) => db_sel.value[k])
}
function db_confirm_delete() {
  const keys = db_selected_keys()
  if (!keys.length) return
  const active = keys.includes('mastery_plan') ? db_stats.value.mastery_plan_active || 0 : 0
  const content =
    active > 0
      ? `确定删除选中的 ${keys.length} 类数据？其中专精计划有 ${active} 条正在训练，会一起删掉（练完可能收到一条「训练室占用」提醒）。`
      : `确定删除选中的 ${keys.length} 类数据？删除后不可恢复。`
  db_dialog.warning({
    title: '删除确认',
    content,
    positiveText: '删除',
    negativeText: '取消',
    onPositiveClick: () => db_delete(keys)
  })
}
async function db_delete(keys) {
  if (db_busy.value) return
  db_busy.value = true
  try {
    await axios.post(`${import.meta.env.VITE_HTTP_URL}/db-admin/delete`, { categories: keys })
    await db_load_stats()
    keys.forEach((k) => (db_sel.value[k] = false))
    db_message.success('删除成功')
  } catch (e) {
    db_message.error(`删除失败：${e?.response?.data?.error || e.message || ''}`)
  } finally {
    db_busy.value = false
  }
}
</script>

<template>
  <div
    class="home-container"
    :class="{
      'home-container--mobile': mobile,
      'home-container--pending': log_pending,
      'home-container--booting': !bootRevealed,
      'home-container--idle': log_idle,
      'home-container--rail': rail_mode,
      'home-container--log-right': rail_mode && log_column_on_right,
      'home-container--log-in-rail': rail_mode && screenshot_column_on_left !== log_column_on_right
    }"
    :aria-busy="log_pending || null"
  >
    <div
      class="log-bg"
      :class="{
        'log-bg--waiting': !bg_shown,
        'log-bg--entering': bg_entering,
        'log-bg--expand-rail': rail_entry === 'expand'
      }"
      :style="{ backgroundImage: `url('${logBackground.url}')` }"
      aria-hidden="true"
      @animationend.self="finish_bg_entry"
    ></div>
    <section
      ref="log_layout"
      class="log-pane"
      :class="{
        'with-screenshot': has_screenshot,
        'has-tasks': task_table_visible,
        'log-pane--single': single_layout,
        'log-pane--rail': rail_mode,
        'log-pane--rail-left': rail_mode && screenshot_column_on_left,
        'log-pane--reveal-content': log_entry,
        'log-pane--reveal-screenshot': screenshot_entry,
        'log-pane--expand-screenshot': screenshot_entry === 'expand',
        'log-pane--reveal-queue': queue_entry,
        'log-pane--expand-rail': rail_entry === 'expand'
      }"
      aria-label="运行日志"
      @animationend.self="apply_log_layout"
    >
      <div
        v-for="column in layout_columns"
        v-show="rail_mode || column.includes('log')"
        :key="column.includes('log') ? 'log' : 'side'"
        class="log-column"
        :class="{
          'log-column--with-log': column.includes('log'),
          'log-column--with-screenshot': column.includes('screenshot'),
          'log-column--screenshot-at-bottom':
            has_screenshot && column.length > 1 && column.at(-1) === 'screenshot'
        }"
      >
        <template v-for="module in column" :key="module">
          <template v-if="module === 'screenshot'">
            <template v-if="has_screenshot">
              <template
                v-for="part in screenshot_handle_on_top(column)
                  ? ['handle', 'image']
                  : ['image', 'handle']"
                :key="part"
              >
                <ScreenshotPreviewImage
                  v-if="part === 'image'"
                  class="log-screenshot"
                  :src="sc_blob"
                  object-fit="contain"
                />
                <div
                  v-else
                  class="log-resizer log-resizer-sc"
                  role="separator"
                  aria-orientation="horizontal"
                  aria-label="调整截图预览大小"
                  @pointerdown="
                    (event) =>
                      resize_log_pane(event, 'screenshot', screenshot_handle_on_top(column))
                  "
                ></div>
              </template>
            </template>
          </template>
          <template v-else-if="module === 'tasks'">
            <div v-if="plan_condition_visible" class="plan-condition">
              <span class="plan-condition-label">当前激活的副表为： </span>
              <span v-for="(x, index) in plan_condition" :key="index" class="plan-condition-name">
                {{ x }}
              </span>
            </div>
            <div
              v-if="task_list.length > 0"
              v-show="task_table_visible"
              :id="`${toolbar_id}-queue`"
              ref="task_queue_elements"
              class="task-table-scroll"
              role="region"
              aria-label="任务列表"
            >
              <n-table
                class="task-table"
                :class="{ 'task-table--names': show_task_names }"
                size="small"
                :bordered="show_task_names"
                :single-line="!show_task_names"
              >
                <thead>
                  <tr>
                    <th class="task-time"><span class="task-time-label">时间</span></th>
                    <th :colspan="show_task_names ? 2 : undefined">任务</th>
                  </tr>
                </thead>
                <tbody>
                  <tr
                    v-for="{
                      task,
                      clock,
                      day,
                      heading,
                      mastery,
                      actions,
                      roomEntries,
                      roomId,
                      roomAgents,
                      roomIndex = 0,
                      refreshTargets,
                      productSwitch,
                      key
                    } in task_rows"
                    :key="key"
                    class="task-group-start"
                  >
                    <td
                      v-if="roomIndex === 0"
                      class="task-time"
                      :rowspan="
                        show_task_names && roomEntries.length ? roomEntries.length : undefined
                      "
                    >
                      <n-popover
                        v-if="day && day !== task_calendar_day"
                        :show="task_date_hint === key"
                        trigger="click"
                        placement="top"
                        @update:show="set_task_date_hint(key, $event)"
                      >
                        <template #trigger>
                          <button
                            type="button"
                            class="task-date-trigger"
                            :aria-label="`${day} ${clock}`"
                            :aria-expanded="task_date_hint === key"
                            @pointerenter="
                              $event.pointerType === 'mouse' && set_task_date_hint(key, true)
                            "
                            @pointerleave="
                              $event.pointerType === 'mouse' && set_task_date_hint(key, false)
                            "
                            @keydown.esc.stop="set_task_date_hint(key, false)"
                          >
                            <time :datetime="task.time">{{ clock }}</time>
                          </button>
                        </template>
                        {{ day }} {{ clock }}
                      </n-popover>
                      <time v-else :datetime="task.time" v-bind="tipProps(day)">{{ clock }}</time>
                      <template v-if="show_task_names && roomEntries.length">
                        <div v-if="task.emergency_recovery_release">自动救急</div>
                        <div v-else-if="task.emergency_staffing">自动救急换班</div>
                        <div v-else-if="task.emergency_dorm">自动救急宿舍安排</div>
                      </template>
                    </td>
                    <td
                      v-if="productSwitch"
                      class="task-content"
                      :colspan="show_task_names ? 2 : undefined"
                    >
                      <div class="task-heading">{{ productSwitch.title }}</div>
                      <div class="task-product-switch">
                        <span class="task-room-label">{{ productSwitch.label }}</span>
                        <span class="task-product-transition">
                          <span
                            v-for="(product, index) in [
                              productSwitch.previous,
                              productSwitch.target
                            ]"
                            :key="index"
                            class="task-product-value"
                          >
                            <span v-if="index">→</span>
                            <img
                              v-if="product"
                              :src="publicAsset(`/product/${product.icon ?? product.value}.png`)"
                              width="18"
                              height="18"
                              alt=""
                            />
                            <span>{{ product?.label ?? '当前未知' }}</span>
                          </span>
                        </span>
                      </div>
                    </td>
                    <template v-else-if="show_task_names">
                      <template v-if="roomIndex < roomEntries.length">
                        <td>{{ roomId }}</td>
                        <td>
                          {{
                            Array.isArray(roomAgents)
                              ? roomAgents.map((name) => name || '_').join(', ')
                              : ''
                          }}
                        </td>
                      </template>
                      <td v-else colspan="2">
                        {{
                          task.display_name ||
                          (typeof task.type === 'string' ? task.type : task.type?.display_value)
                        }}{{ task.meta_data ? ' ' + task.meta_data : '' }}
                      </td>
                    </template>
                    <td v-else class="task-content">
                      <div class="task-heading">
                        <TaskActionSubjects
                          v-if="actions.length"
                          :actions="actions"
                          :facility-plan="plan"
                          :size="24"
                        />
                        <template v-for="(token, index) in heading" :key="index">
                          <button
                            v-if="!actions.length && token.type === 'operator'"
                            type="button"
                            class="task-operator-button"
                            :class="{ 'task-operator-button--named': token.showName }"
                            :aria-label="token.name"
                            :data-tip="token.name"
                            @click="show_operator_hint(token.name, $event)"
                            @focus="show_operator_hint(token.name, $event)"
                            @blur="operator_hint = null"
                            @keydown.esc="operator_hint = null"
                          >
                            <log-operator
                              :name="token.name"
                              :show-name="token.showName"
                              :size="24"
                              :tabindex="-1"
                            />
                          </button>
                          <span
                            v-else-if="!actions.length && token.type === 'group'"
                            class="task-subject"
                            >{{ token.text }}</span
                          >
                          <span v-else-if="!actions.length">{{ token.text }}</span>
                        </template>
                      </div>
                      <div v-if="task.emergency_recovery_release" class="task-flag">自动救急</div>
                      <div v-else-if="task.emergency_staffing" class="task-flag">自动救急换班</div>
                      <div v-else-if="task.emergency_dorm" class="task-flag">自动救急宿舍安排</div>
                      <div v-if="mastery" class="task-facilities">
                        <div
                          v-if="mastery.room"
                          class="task-room-label"
                          v-bind="tipProps(mastery.room)"
                        >
                          {{ mastery.label }}
                        </div>
                        <div
                          class="task-mastery-detail"
                          :class="{ 'task-mastery-detail--unplaced': !mastery.room }"
                        >
                          <template v-for="(token, index) in mastery.tokens" :key="index">
                            <button
                              v-if="token.type === 'operator'"
                              type="button"
                              class="task-operator-button"
                              :aria-label="token.name"
                              :data-tip="token.name"
                              @click="show_operator_hint(token.name, $event)"
                              @focus="show_operator_hint(token.name, $event)"
                              @blur="operator_hint = null"
                              @keydown.esc="operator_hint = null"
                            >
                              <log-operator :name="token.name" :size="24" :tabindex="-1" />
                            </button>
                            <span
                              v-else-if="token.type === 'mastery'"
                              class="task-mastery"
                              role="img"
                              :aria-label="token.text"
                              :data-tip="token.text"
                              ><template v-for="(level, position) in token.levels" :key="position"
                                ><span v-if="position" aria-hidden="true"> → </span
                                ><img
                                  :src="mastery_icons[level]"
                                  width="20"
                                  height="18"
                                  alt=""
                                  aria-hidden="true" /></template
                            ></span>
                            <span v-else>{{ token.text }}</span>
                          </template>
                        </div>
                      </div>
                      <div v-if="roomEntries.length" class="task-facilities">
                        <div v-for="[key, value] in roomEntries" :key="key" class="task-facility">
                          <div class="task-room-label" v-bind="tipProps(key)">
                            {{ queueTaskRoom(task, key, plan) }}
                          </div>
                          <div class="task-operators">
                            <button
                              v-for="(name, index) in value"
                              :key="index"
                              type="button"
                              class="task-operator-button"
                              :aria-label="operator_hint_name(name)"
                              :data-tip="operator_hint_name(name)"
                              @click="show_operator_hint(name, $event)"
                              @focus="show_operator_hint(name, $event)"
                              @blur="operator_hint = null"
                              @keydown.esc="operator_hint = null"
                            >
                              <log-operator :name="name || '_'" :size="24" :tabindex="-1" />
                            </button>
                          </div>
                        </div>
                      </div>
                      <div v-if="refreshTargets.length" class="task-refresh-targets">
                        <div
                          v-for="(target, index) in refreshTargets"
                          :key="`${target.id}:${index}`"
                          class="task-room-label"
                          v-bind="tipProps(target.id)"
                        >
                          {{ target.label }}
                        </div>
                      </div>
                    </td>
                  </tr>
                </tbody>
              </n-table>
            </div>
            <div
              v-if="task_list.length > 0"
              v-show="task_table_visible"
              class="log-resizer log-resizer-task"
              role="separator"
              aria-orientation="horizontal"
              aria-label="调整任务列表高度"
              @pointerdown="(event) => resize_log_pane(event, 'task')"
            ></div>
          </template>
          <LogDailyStatus
            v-else-if="module === 'daily' && !daily_in_log && daily_overview.items.length"
            class="log-daily-module"
            :items="daily_overview.items"
            :game-day="daily_overview.gameDay"
            :log-date="log_date"
            standalone
          />
          <log-output
            v-else-if="module === 'log'"
            class="log"
            :lines="log_lines"
            :operator-names="operator_names"
            :facility-plan="plan"
            :compact="mobile"
            :concise="log_concise"
            :running="running"
            :auto-scroll="auto_scroll"
            :show-alternate-view="daily_view_visible"
          >
            <template #history="{ at }">
              <SessionLink
                class="log-history-link"
                :to="{ name: 'log_schedule', query: { at: String(at) } }"
                data-tip="在日志调度中查看"
                aria-label="在日志调度中查看这条记录"
              >
                <HistoryIcon aria-hidden="true" />
              </SessionLink>
            </template>
            <template v-if="daily_toggle_available" #title>
              <button
                class="log-daily-toggle"
                type="button"
                :aria-label="
                  daily_view_visible ? '今日任务，切换到运行日志' : '运行日志，切换到今日任务'
                "
                @click="toggle_daily_view"
              >
                {{ daily_view_visible ? '今日任务' : '运行日志' }}
                <DailyViewSwitchIcon aria-hidden="true" />
              </button>
            </template>
            <template
              v-if="daily_view_visible || (daily_in_log && displayed_daily_items.length)"
              #[daily_slot]
            >
              <LogDailyStatus
                :items="displayed_daily_items"
                :game-day="displayed_daily_game_day"
                :log-date="log_date"
                :alternate="daily_view_visible"
                :loading="daily_status_loading"
              />
            </template>
          </log-output>
        </template>
      </div>
      <div
        v-if="rail_mode"
        class="log-resizer log-resizer-rail"
        role="separator"
        aria-orientation="vertical"
        :aria-label="screenshot_column_on_left ? '调整左侧栏宽度' : '调整右侧栏宽度'"
        @pointerdown="resize_rail_column"
      ></div>
    </section>
    <n-popover
      v-if="operator_hint"
      :show="true"
      trigger="manual"
      placement="top"
      :x="operator_hint.x"
      :y="operator_hint.y"
      :show-arrow="false"
      @clickoutside="operator_hint = null"
    >
      {{ operator_hint.name }}
    </n-popover>
    <div class="log-toolbar">
      <div
        ref="action_bar"
        class="action-container"
        :class="{ 'action-container--paused': running && maintenance_pause }"
      >
        <div ref="action_group" class="action-buttons" role="group" aria-label="运行操作">
          <div class="execution-control">
            <drop-down
              v-if="running"
              glass-menu
              :select="select_stop_action"
              :options="stop_options"
              :type="maintenance_pause ? 'warning' : 'error'"
              :up="true"
              menu-label="停止选项"
              :disabled="waiting"
            >
              <n-button
                v-if="maintenance_pause"
                type="warning"
                @click="cancel_pause"
                :loading="cancelling_pause"
                :disabled="waiting || cancelling_pause"
              >
                <template #icon>
                  <n-icon><play-icon /></n-icon>
                </template>
                <span class="btn-text">取消暂停</span>
              </n-button>
              <n-button v-else type="error" @click="stop" :loading="waiting" :disabled="waiting">
                <template #icon>
                  <n-icon>
                    <stop-icon />
                  </n-icon>
                </template>
                <span class="btn-text">立即停止</span>
              </n-button>
            </drop-down>
            <div v-if="running && maintenance_pause" class="maintenance-pause-notice" role="status">
              <n-text type="warning">计划暂停中，设定结束时间 {{ pause_end }}</n-text>
            </div>
            <n-text
              v-if="running && stop_after_round"
              type="warning"
              class="round-stop-notice"
              role="status"
            >
              将在本轮结束后停止
            </n-text>
            <start-schedule
              v-if="!running"
              glass-menu
              :start="start"
              :start-options="start_options"
              :waiting="waiting || !!pending_start"
            />
          </div>
          <div class="task-action">
            <n-button
              class="add-task-action"
              type="warning"
              aria-label="新增任务"
              data-tip="新增任务"
              :loading="task_dialog_loading"
              @click="openTaskDialog"
            >
              <template #icon>
                <n-icon>
                  <add-icon />
                </n-icon>
              </template>
              <span class="btn-text">新增任务</span>
            </n-button>
          </div>
          <n-button
            class="database-action"
            type="info"
            aria-label="数据库管理"
            data-tip="数据库管理"
            @click="db_toggle_panel"
          >
            <template #icon>
              <n-icon>
                <layers-outline-icon />
              </n-icon>
            </template>
            <span v-if="!mobile" class="btn-text">数据库管理</span>
          </n-button>
        </div>
        <div class="process-status" aria-live="polite">
          <ProcessControl ref="process_control" compact :running="running" />
        </div>
      </div>
      <div
        class="log-view-controls"
        role="group"
        aria-label="日志显示选项"
        :inert="log_idle || null"
      >
        <div v-if="!mobile" class="view-toggle-island">
          <n-button
            v-for="option in log_view_options"
            :key="option.className"
            text
            class="view-toggle"
            :class="option.className"
            :aria-label="option.label"
            :aria-pressed="option.state.value"
            :aria-controls="
              option.className === 'task-table-toggle' && task_list.length
                ? `${toolbar_id}-queue`
                : undefined
            "
            :data-tip="option.state.value ? option.disableTitle : option.enableTitle"
            @click="toggle_log_view(option)"
          >
            <template #icon>
              <span
                class="view-toggle-icon"
                :class="{ 'view-toggle-icon--slashed': !option.activeIcon }"
              >
                <n-icon :component="(option.state.value && option.activeIcon) || option.icon" />
              </span>
            </template>
          </n-button>
        </div>
        <n-popover
          v-else
          v-model:show="show_view_controls"
          trigger="click"
          placement="top-end"
          :show-arrow="false"
          :internal-trap-focus="true"
          @clickoutside="dismiss_view_controls"
          :theme-overrides="{
            padding: '4px',
            borderRadius: '999px',
            color: theme === 'dark' ? 'rgba(52, 52, 58, 0.96)' : 'rgba(255, 255, 255, 0.96)',
            ...(theme === 'dark'
              ? { boxShadow: '0 0 0 1px rgba(255, 255, 255, 0.12), 0 8px 24px rgba(0, 0, 0, 0.45)' }
              : {})
          }"
          style="backdrop-filter: blur(20px) saturate(1.1)"
        >
          <template #trigger>
            <div class="view-options-anchor">
              <n-button
                text
                class="view-options-trigger"
                aria-label="日志显示选项"
                data-tip="日志显示选项"
                aria-haspopup="dialog"
                :aria-expanded="show_view_controls"
                :aria-controls="`${toolbar_id}-view-controls`"
              >
                <template #icon><n-icon :component="MoreIcon" /></template>
              </n-button>
            </div>
          </template>
          <div
            :id="`${toolbar_id}-view-controls`"
            class="log-view-actions"
            role="dialog"
            aria-label="日志显示选项"
          >
            <n-button
              v-for="option in log_view_options"
              :key="option.className"
              text
              class="view-toggle"
              :class="option.className"
              :aria-label="option.label"
              :aria-pressed="option.state.value"
              :aria-controls="
                option.className === 'task-table-toggle' && task_list.length
                  ? `${toolbar_id}-queue`
                  : undefined
              "
              :data-tip="option.state.value ? option.disableTitle : option.enableTitle"
              @click="toggle_log_view(option)"
            >
              <template #icon>
                <span
                  class="view-toggle-icon"
                  :class="{ 'view-toggle-icon--slashed': !option.activeIcon }"
                >
                  <n-icon :component="(option.state.value && option.activeIcon) || option.icon" />
                </span>
              </template>
            </n-button>
          </div>
        </n-popover>
      </div>
    </div>
    <component :is="TaskDialog" v-if="TaskDialog" />
    <n-modal
      v-model:show="show_db_admin"
      preset="card"
      transform-origin="center"
      style="width: min(480px, calc(100vw - 32px)); max-height: calc(100dvh - 48px)"
      content-style="overflow: auto"
    >
      <template #header>
        <div>数据库管理</div>
      </template>
      <div class="db-maintenance">
        <template v-if="db_maintenance">
          <p>
            数据库 {{ db_format_size(db_maintenance.database_bytes) }}， 空闲页
            {{ db_format_size(db_maintenance.reclaimable_bytes) }}。
          </p>
          <p>
            删除记录后可整理数据库以回收空闲空间，保留现有记录。请先停止任务，整理可能需要一分钟。
          </p>
          <n-button
            :loading="db_busy"
            :disabled="db_busy || db_loading || running || db_maintenance.busy"
            @click="db_maintain('compact')"
            >整理数据库</n-button
          >
          <label class="db-limit-label" for="db-backup-limit">备份大小上限（MiB）</label>
          <div class="db-limit-actions">
            <n-input-number
              v-model:value="db_limit"
              :input-props="{ id: 'db-backup-limit' }"
              :min="1"
              :max="db_maintenance.max_backup_limit_mib"
              :precision="0"
              :disabled="db_busy || db_loading || running || db_maintenance.busy"
            />
            <n-button
              :loading="db_busy"
              :disabled="
                db_busy ||
                db_loading ||
                running ||
                db_maintenance.busy ||
                !db_limit ||
                db_limit === db_maintenance.backup_limit_mib
              "
              @click="db_maintain('limit')"
              >保存上限</n-button
            >
          </div>
          <p>
            默认 16 MiB，可设为 1–{{ db_maintenance.max_backup_limit_mib }} MiB。 同时限制
            ZIP、解压后的配置与数据总量，以及恢复前备份；调大上限会增加内存占用。
            设置仅用于当前实例，恢复备份或切换档案后仍保留。
          </p>
          <p v-if="running || db_maintenance.busy">
            请等待任务和其他维护操作结束后再整理或调整上限。
          </p>
        </template>
        <n-alert v-if="db_result" type="success" aria-live="polite">{{ db_result }}</n-alert>
        <n-alert v-if="db_error" type="error" aria-live="polite">{{ db_error }}</n-alert>
        <n-button :loading="db_loading" :disabled="db_busy || db_loading" @click="db_load_stats"
          >刷新数据库信息</n-button
        >
      </div>
      <div class="db-admin-body">
        <div class="db-admin-group" v-for="g in db_groups" :key="g.key">
          <n-checkbox
            :checked="db_group[g.key].checked"
            :indeterminate="db_group[g.key].indeterminate"
            @update:checked="(v) => db_toggle_group(g.key, v)"
          >
            {{ g.label }}
          </n-checkbox>
          <div class="db-admin-items">
            <div class="db-admin-item" v-for="k in g.items" :key="k">
              <n-checkbox :checked="db_sel[k]" @update:checked="(v) => (db_sel[k] = v)">
                {{ db_cat_labels[k] }}
              </n-checkbox>
              <span class="db-cat-count">{{ db_stats[k] ?? 0 }} 条</span>
            </div>
          </div>
        </div>
      </div>
      <template #footer>
        <div class="db-admin-footer">
          <n-checkbox
            :checked="db_all.checked"
            :indeterminate="db_all.indeterminate"
            @update:checked="db_toggle_all"
          >
            全选
          </n-checkbox>
          <n-button
            type="error"
            size="small"
            :disabled="db_busy || db_loading || !db_any_selected"
            @click="db_confirm_delete"
          >
            删除选中
          </n-button>
        </div>
      </template>
    </n-modal>
  </div>
</template>

<style scoped lang="scss">
.log-history-link {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 20px;
  height: 20px;
  margin-inline-start: 4px;
  vertical-align: middle;
  border-radius: calc(4px * var(--mower-corner-scale));
  corner-shape: var(--mower-corner-shape);
  color: currentColor;
  opacity: 0.74;
  text-decoration: none;
}

@media (hover: hover) and (pointer: fine) {
  .log-history-link:hover,
  .log-daily-toggle:hover {
    background: var(--mower-control-hover);
    opacity: 1;
  }
}

.log-history-link:focus-visible {
  opacity: 1;
  outline: 2px solid var(--lg-focus);
}

.log-history-link svg {
  width: 14px;
  height: 14px;
}

@property --log-screenshot-entry {
  syntax: '<number>';
  inherits: false;
  initial-value: 1;
}

@property --log-rail-entry {
  syntax: '<number>';
  inherits: false;
  initial-value: 1;
}

@property --log-rail-track {
  syntax: '<length>';
  inherits: true;
  initial-value: 0px;
}

@keyframes reveal-log-screenshot {
  from {
    --log-screenshot-entry: 0;
  }
}

@keyframes reveal-log-rail {
  from {
    --log-rail-entry: 0;
  }
}

@keyframes reveal-log-preview {
  from {
    overflow: clip;
    opacity: 0.55;
  }
  to {
    overflow: clip;
    opacity: 1;
  }
}

@keyframes reveal-log-queue {
  from {
    min-height: 0;
    opacity: 0.72;
  }
}

@keyframes reveal-log-layer {
  from {
    opacity: 0;
  }
}

.home-container,
.log-view-actions {
  --log-press-time: 60ms;
  --log-feedback-time: 120ms;
  --log-feedback-ease: cubic-bezier(0.165, 0.84, 0.44, 1);
}

.home-container {
  --log-startup-reveal: v-bind(startupReveal);
  /* 与 logLayout.js 的 RAIL_GAP 保持一致。 */
  --log-rail-gap: 24px;
  --log-hairline: 1px;
  --log-label-weight: 600;
  --log-stack-max-width: v-bind(STACKED_SCREENSHOT_MAX_WIDTH + 'px');
  --log-stack-shot-max-height: min(45vh, 500px);
  --log-mono-font:
    'Cascadia Mono', Consolas, 'Microsoft YaHei', 'SF Mono', 'Menlo', 'PingFang SC', monospace;
  --log-rule: rgb(128 128 128 / 18%);
  --log-shot-shadow: var(--mower-shadow-2);
  /* 截图位于列底时，阴影只能用 --log-bottom-shot-shadow-space 预留的余量：
     同一组阴影缩小到向下不超过 8px，两侧仍收在画面内。 */
  --log-bottom-shot-shadow: 0 1px 1px rgb(24 25 28 / 12%), 0 4px 8px -4px rgb(24 25 28 / 24%);
  --log-bottom-shot-shadow-space: 8px;
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  grid-template-rows: minmax(120px, 1fr) auto;
  gap: 0;
  min-height: 0;
  overflow: hidden;
  position: relative;
  isolation: isolate;
}

@media (min-resolution: 2dppx) {
  .home-container {
    --log-hairline: 0.5px;
  }
}

@media (min-resolution: 3dppx) {
  .home-container {
    --log-hairline: 0.333333px;
  }
}

.log-pane {
  --log-resizer-size: 8px;
  --log-screenshot-size: calc(var(--log-sc-h, 270px) * var(--log-screenshot-entry, 1));
  --log-screenshot-aspect: var(--log-sc-aspect, calc(16 / 9));
  --log-screenshot-width: min(
    var(--log-stack-max-width),
    calc(
      min(var(--log-sc-h, 270px), var(--log-stack-shot-max-height)) * var(--log-screenshot-aspect)
    )
  );
  grid-row: 1;
  z-index: 1;
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  grid-template-rows: minmax(0, 1fr);
  min-height: 0;
  min-width: 0;
  overflow: auto;
  position: relative;

  &.log-pane--expand-screenshot {
    animation: reveal-log-screenshot var(--log-startup-reveal);
  }

  &.log-pane--expand-rail {
    animation: reveal-log-rail var(--log-startup-reveal);

    &.log-pane--expand-screenshot {
      animation:
        reveal-log-screenshot var(--log-startup-reveal),
        reveal-log-rail var(--log-startup-reveal);
    }
  }
}

.log-column {
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
}

.log-column--screenshot-at-bottom {
  --log-shot-shadow: var(--log-bottom-shot-shadow);
}

.log-daily-module {
  overflow: hidden;
}

.log-pane--reveal-screenshot .log-screenshot {
  animation: reveal-log-preview var(--log-startup-reveal);
}

.log-pane--reveal-queue .task-table-scroll {
  animation: reveal-log-queue var(--log-startup-reveal);
}

.log-pane--reveal-content .log {
  animation: reveal-log-layer var(--log-startup-reveal);
}

.home-container .log-pane.log-pane--rail {
  --log-rail-track: calc(var(--log-rail-w, 480px) * var(--log-rail-entry, 1));
  --log-rail-spacing: calc(var(--log-rail-gap) * var(--log-rail-entry, 1));
  --log-screenshot-width: min(
    var(--log-rail-w, 480px),
    calc(var(--log-sc-h, 270px) * var(--log-screenshot-aspect))
  );
  grid-template-columns: minmax(0, 1fr) var(--log-rail-track);
  column-gap: var(--log-rail-spacing);
  overflow: hidden;

  &:has(> .log-column--screenshot-at-bottom) {
    overflow: clip;
    overflow-clip-margin: var(--log-bottom-shot-shadow-space);
  }

  .log-column {
    overflow: hidden auto;
  }

  .log-column--screenshot-at-bottom {
    margin: calc(-1 * var(--log-bottom-shot-shadow-space));
    padding: var(--log-bottom-shot-shadow-space);
  }

  &.log-pane--rail-left {
    grid-template-columns: var(--log-rail-track) minmax(0, 1fr);

    .log-resizer-rail {
      left: calc(var(--log-rail-track) + (var(--log-rail-spacing) - 8px) / 2);
      right: auto;
    }
  }

  .plan-condition {
    padding: 2px 4px 6px;
  }

  .task-table-scroll {
    flex: 1 1 0;
    min-height: 0;
    max-height: none;
  }

  .log-column--with-log .task-table-scroll {
    flex: 0 1 auto;
    max-height: min(240px, 28%);
  }

  .task-table-scroll:has(~ :is(.log-screenshot, .log-daily-module)) {
    flex-grow: 0;
    flex-basis: auto;
  }

  .log-resizer-task {
    display: none;
  }

  .log {
    flex: 1 1 0;
    min-height: min(var(--log-min-h, 120px), v-bind(railLogMinHeightPercent));
  }

  .log-screenshot {
    max-width: min(100%, var(--log-screenshot-width));
    max-height: none;

    :deep(img) {
      width: var(--log-screenshot-width);
      max-width: none;
      max-height: none;
    }
  }
}

.home-container:not(.home-container--mobile) .log-pane:not(.log-pane--rail) {
  --log-stacked-task-width: min(100%, var(--log-stack-max-width));

  &.with-screenshot:not(.log-pane--single) {
    --log-stacked-task-width: min(100%, var(--log-screenshot-width));
  }

  .task-table-scroll,
  .log-resizer-task {
    max-width: var(--log-stacked-task-width);
  }
}

.log-screenshot {
  width: 100%;
  max-width: min(100%, var(--log-screenshot-width));
  align-self: start;
  flex: none;
  height: var(--log-screenshot-size);
  min-height: 0;
  max-height: var(--log-stack-shot-max-height);
  border-radius: calc(8px * var(--mower-corner-scale));
  corner-shape: var(--mower-corner-shape);
  z-index: 15;

  :deep(img) {
    display: block;
    flex: none;
    align-self: flex-start;
    width: auto;
    height: auto;
    max-width: 100%;
    max-height: min(var(--log-sc-h, 270px), var(--log-stack-shot-max-height));
    border-radius: inherit;
    corner-shape: inherit;
    box-shadow: var(--log-shot-shadow);
  }
}

.log-resizer {
  flex: none;
  width: 100%;
  height: var(--log-resizer-size);
  cursor: row-resize;
  position: relative;
  z-index: 25;
  touch-action: none;
  user-select: none;

  &::after {
    content: '';
    position: absolute;
    left: 0;
    right: 0;
    top: 50%;
    height: var(--log-hairline);
    background: transparent;
    transition: background-color var(--log-feedback-time) var(--log-feedback-ease);
  }

  &:active::after {
    background: color-mix(in srgb, var(--lg-focus) 45%, transparent);
  }
}

@media (hover: hover) and (pointer: fine) {
  .log-resizer:hover::after {
    background: color-mix(in srgb, var(--lg-focus) 45%, transparent);
  }
}

.log-resizer-sc {
  height: calc(var(--log-resizer-size) * var(--log-screenshot-entry, 1));
  max-width: min(100%, var(--log-screenshot-width));
}

.log-resizer-rail {
  position: absolute;
  top: 0;
  right: calc(var(--log-rail-track) + (var(--log-rail-spacing) - 8px) / 2);
  bottom: 0;
  z-index: 30;
  width: 8px;
  height: auto;
  cursor: col-resize;

  &::after {
    top: 0;
    right: auto;
    bottom: 0;
    left: 50%;
    width: var(--log-hairline);
    height: auto;
  }
}

.task-table-scroll {
  flex: 0 1 auto;
  width: 100%;
  max-width: 100%;
  min-width: 0;
  min-height: 48px;
  max-height: var(--log-task-h, min(240px, 28vh));
  overflow: auto;
  scrollbar-width: thin;
}

.log-pane--single .task-table-scroll {
  min-height: 90px;
}

/* 任务列表不预留滚动条空间；能悬停的设备只在悬停或键盘聚焦时显示滚动条。 */
@media (hover: hover) and (pointer: fine) {
  .task-table-scroll {
    scrollbar-color: transparent transparent;
  }

  .task-table-scroll:is(:hover, :focus-within) {
    scrollbar-color: var(--window-shell-scrollbar-thumb) transparent;
  }
}

.task-table {
  width: 100%;
  background: transparent;

  :deep(th),
  :deep(td) {
    background: transparent !important;
  }
}

.task-table--names {
  th {
    padding: 2px 16px;
  }

  td {
    height: 24px;
    padding: 2px 8px;

    &:last-child {
      width: 100%;
    }
  }
}

/* 头像列表只保留表头下沿和任务之间的细线，不画竖线和外框。 */
.task-table:not(.task-table--names) {
  table-layout: fixed;

  :deep(th),
  :deep(td) {
    border: 0 !important;
  }

  th {
    padding: 2px 8px 6px;
    color: var(--mower-text-muted, #8a9099);
    font-size: 12px;
    font-weight: var(--log-label-weight);
    letter-spacing: 0.06em;
    background: linear-gradient(var(--log-rule) 0 0) left bottom / 100% var(--log-hairline)
      no-repeat !important;
  }

  .task-time-label {
    display: inline-flex;
    align-items: center;
    vertical-align: middle;
    gap: 4px;

    &::before {
      content: '';
      display: inline-block;
      width: 3px;
      height: 0.9em;
      border-radius: 1px;
      background: var(--lg-primary);
    }
  }

  td {
    height: auto;
    padding: 4px 8px;
    line-height: 22px;
  }

  tbody tr.task-group-start:not(:first-child) td {
    background: linear-gradient(var(--log-rule) 0 0) left top / 100% var(--log-hairline) no-repeat !important;
  }
}

.task-table:not(.task-table--names) .task-time {
  width: 64px;
  text-align: start;
  vertical-align: top;
  white-space: nowrap;
  font-variant-numeric: tabular-nums;
}

.task-date-trigger {
  padding: 0;
  border: 0;
  background: none;
  color: inherit;
  font: inherit;
  cursor: pointer;
  text-decoration: underline dotted color-mix(in srgb, currentColor 35%, transparent);
  text-underline-offset: 3px;
}

.task-date-trigger:focus-visible {
  outline: 1px solid var(--mower-primary);
  outline-offset: 2px;
}

.task-content {
  min-width: 0;
  vertical-align: top;
}

.task-heading {
  font-size: 14px;
  font-weight: var(--log-label-weight);
  line-height: 22px;
  overflow-wrap: anywhere;
}

.task-heading :deep(.task-action-subjects__people) {
  gap: 1px;
}

.task-heading :deep(.task-action-subjects__count) {
  margin-inline-start: 0;
  padding-inline: 2px;
}

.task-heading .task-operator-button {
  vertical-align: middle;
}

.task-heading .task-operator-button--named {
  margin-inline-start: 4px;
  border-radius: calc(4px * var(--mower-corner-scale));
  corner-shape: var(--mower-corner-shape);
}

.task-subject {
  color: var(--lg-primary);
  font-weight: 600;
}

.task-mastery {
  display: inline-flex;
  align-items: center;
  vertical-align: middle;
  white-space: nowrap;
}

.task-mastery img {
  width: 20px;
  height: 18px;
  object-fit: contain;
}

.task-mastery-detail {
  min-width: 0;
  overflow-wrap: anywhere;
}

.task-mastery-detail .task-operator-button {
  vertical-align: middle;
}

.task-mastery-detail--unplaced {
  grid-column: 1 / -1;
}

.task-facilities {
  display: grid;
  grid-template-columns: max-content minmax(0, 1fr);
  gap: 4px 8px;
  align-items: center;
  margin-top: 2px;
}

.task-refresh-targets {
  display: grid;
  gap: 4px;
  margin-top: 2px;
}

.task-product-switch,
.task-product-transition {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
}

.task-product-switch {
  column-gap: 8px;
  margin-top: 2px;
}

.task-product-transition {
  column-gap: 4px;
  min-width: 0;
  font-size: 13px;
  line-height: 24px;
}

.task-product-value {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  min-width: 0;
  overflow-wrap: anywhere;
}

.task-product-value img {
  flex: none;
  object-fit: contain;
}

.task-facility {
  display: contents;
}

.task-flag {
  color: var(--lg-btn-warning-label);
  font-size: 12px;
  line-height: 16px;
}

.plan-condition {
  display: flex;
  flex: none;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 4px 10px;
  font-size: 13px;
}

.plan-condition-label {
  color: var(--mower-text-muted, #8a9099);
}

.plan-condition-name {
  color: var(--lg-primary);
}

.task-operators {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px;
}

.task-room-label {
  white-space: nowrap;
  font-size: 13px;
  line-height: 24px;
  font-weight: 400;
  color: var(--mower-text-muted, #8a9099);
}

.task-operator-button {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 24px;
  height: 24px;
  padding: 0;
  border: 0;
  border-radius: 50%;
  background: transparent;
  color: inherit;
  font: inherit;
  cursor: pointer;
  touch-action: manipulation;
}

.task-operator-button :deep(.log-operator) {
  display: inline-flex;
  align-items: center;
  line-height: 1;
}

.task-operator-button:focus-visible {
  outline: 2px solid var(--mower-primary, #18a058);
  outline-offset: 2px;
}

.log {
  flex: 1 0 var(--log-min-h, 120px);
  height: auto !important;
  min-height: var(--log-min-h, 120px);
  overflow: hidden;
}

.home-container--mobile .log.log-output--alternate {
  flex-basis: auto;
}

.home-container--mobile .task-table-scroll:has(~ .log.log-output--alternate) {
  flex-shrink: 0;
}

.home-container:not(.home-container--mobile) :deep(.log-output__alternate) {
  overflow-y: auto;
  overscroll-behavior-y: contain;
}

.log-daily-toggle {
  display: inline-flex;
  flex: 0 0 var(--log-gutter);
  align-items: center;
  gap: 2px;
  min-height: 24px;
  padding: 0;
  border: 0;
  border-radius: calc(4px * var(--mower-corner-scale));
  corner-shape: var(--mower-corner-shape);
  background: transparent;
  color: inherit;
  font: inherit;
  font-size: 12px;
  white-space: nowrap;
  cursor: pointer;
  pointer-events: auto;
}

.log-daily-toggle:focus-visible {
  outline: 2px solid var(--lg-focus);
  outline-offset: -2px;
}

.log-daily-toggle svg {
  width: 12px;
  height: 12px;
  color: var(--mower-text-muted);
}

.log-toolbar {
  grid-row: 2;
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.log-toolbar .action-container {
  flex: 1 1 auto;
}

.action-container {
  z-index: 1;
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 12px;
  min-width: 0;
  padding-top: 12px;
  margin-bottom: 4px;
  border-top: 1px solid rgb(128 128 128 / 16%);
  position: relative;

  :deep(.n-button) {
    white-space: nowrap;
    flex-shrink: 0;
  }
}

.action-buttons {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  min-width: 0;
}

.execution-control,
.task-action {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.execution-control :deep(.start-label) {
  display: inline;
}

.execution-control {
  position: relative;
}

.maintenance-pause-notice {
  position: absolute;
  bottom: calc(100% + 6px);
  left: 0;
  white-space: nowrap;
  font-size: 12px;
  line-height: 16px;
}

.round-stop-notice {
  position: absolute;
  top: calc(100% + 2px);
  left: 50%;
  transform: translateX(-50%);
  font-size: 10px;
  line-height: 10px;
  white-space: nowrap;
}

.log-view-controls,
.log-view-actions {
  --view-control-color: #5b5f66;
  --view-control-muted: #9298a1;
  --view-control-hover-bg: rgba(40, 37, 35, 0.07);
  --view-control-pressed-bg: rgba(40, 37, 35, 0.12);
}

.log-view-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px;
  max-width: calc(100vw - 32px);
}

.log-view-actions :deep(.n-button) {
  flex: 0 0 44px;
  min-width: 44px;
  min-height: 44px;
}

.log-view-controls {
  position: relative;
  z-index: 30;
  display: flex;
  flex: 0 0 auto;
  align-items: center;
  gap: 8px;
  margin-left: auto;
  padding-block: 6px 4px;
}

.view-toggle-island {
  display: inline-flex;
  align-items: center;
  gap: 0;
  padding: 3px;
  overflow: hidden;
}

.view-options-anchor {
  position: relative;
  display: inline-flex;
}

.view-options-anchor::before {
  content: '';
  position: absolute;
  inset: 4px;
  pointer-events: none;
}

.view-toggle-island,
.view-options-anchor::before {
  border: var(--log-hairline) solid rgba(24, 25, 28, 0.08);
  border-radius: 999px;
  background: linear-gradient(145deg, var(--lg-surface-top), var(--lg-surface-bottom));
  box-shadow: var(--mower-shadow-1);
}

html[data-mower-theme='dark'] .log-view-controls,
html[data-window-shell-theme='dark'] .log-view-controls,
html[data-mower-theme='dark'] .log-view-actions,
html[data-window-shell-theme='dark'] .log-view-actions {
  --view-control-color: #c1c5cc;
  --view-control-muted: #858b95;
  --view-control-hover-bg: rgba(255, 255, 255, 0.08);
  --view-control-pressed-bg: rgba(255, 255, 255, 0.13);
}

html[data-mower-theme='dark'] .view-toggle-island,
html[data-window-shell-theme='dark'] .view-toggle-island,
html[data-mower-theme='dark'] .view-options-anchor::before,
html[data-window-shell-theme='dark'] .view-options-anchor::before {
  border-color: rgba(244, 240, 229, 0.1);
}

.view-toggle-icon {
  position: relative;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 20px;
  height: 20px;
}

.view-toggle-icon--slashed::after {
  content: '';
  position: absolute;
  top: 50%;
  left: 50%;
  width: 1.5px;
  height: 26px;
  border-radius: 1px;
  background: currentColor;
  opacity: 0;
  transform: translate(-50%, -50%) rotate(-45deg);
  pointer-events: none;
}

.view-toggle[aria-pressed='false'] .view-toggle-icon--slashed::after {
  opacity: 1;
}

.home-container--mobile {
  --log-row-inset: 10px;
  --log-compact-time-column: 68px;
  width: 100%;
  height: 100%;
  padding: 0 16px 12px;
  box-sizing: border-box;

  .log-pane {
    --log-resizer-size: 24px;
    --log-screenshot-width: calc(var(--log-sc-h, 270px) * var(--log-screenshot-aspect));
  }

  .task-table :is(th, td) {
    padding-inline-start: var(--log-row-inset);
  }

  .task-table .task-time {
    box-sizing: border-box;
    width: var(--log-compact-time-column);
    min-width: var(--log-compact-time-column);
    max-width: var(--log-compact-time-column);
    padding-inline-end: 2px;
    text-align: start;
    vertical-align: top;
    white-space: normal;
    overflow-wrap: anywhere;
  }

  .task-time :is(time, .task-date-trigger) {
    font-family: var(--log-mono-font);
    font-size: 11px;
  }

  .task-table--names {
    border-inline-width: 0;
  }

  .log-resizer {
    color: var(--mower-text-muted, #8a9099);

    &::after {
      background: var(--log-rule);
    }

    &::before {
      content: '';
      position: absolute;
      z-index: 1;
      top: 50%;
      left: 50%;
      width: 28px;
      height: 3px;
      border-radius: 2px;
      background: currentColor;
      transform: translate(-50%, -50%);
    }

    &:active::before {
      color: var(--lg-primary);
    }
  }

  .log-screenshot {
    max-height: none;
    border-radius: calc(6px * var(--mower-corner-scale));

    :deep(img) {
      max-height: var(--log-sc-h, 270px);
    }
  }

  .log-toolbar {
    display: flex;
    flex-wrap: nowrap;
    align-items: center;
    gap: 8px;
  }

  .action-container {
    flex: 1 1 auto;
    gap: 8px;
    margin-inline: 0;
    padding-top: 8px;
  }

  .action-buttons {
    flex-wrap: nowrap;
  }

  .execution-control :deep(.n-button),
  .add-task-action,
  .database-action {
    min-height: 44px;
  }

  .add-task-action .btn-text {
    display: none;
  }

  .add-task-action,
  .database-action {
    display: inline-flex;
    width: 44px;
    padding-inline: 0;

    :deep(.n-button__icon) {
      margin: 0;
    }
  }

  .log-view-controls {
    position: static;
    padding-block: 8px 2px;
  }

  .log-view-controls :deep(.view-options-trigger) {
    min-width: 44px;
    min-height: 44px;
  }
}

@container main-content (max-width: 400px) {
  .home-container--mobile {
    padding-inline: 12px;

    .action-buttons {
      gap: 4px;
    }
  }
}

@container main-content (max-width: 380px) {
  .home-container--mobile {
    .log-toolbar,
    .action-buttons,
    .task-action {
      gap: 2px;
    }

    .add-task-action,
    .database-action {
      width: 30px;
      min-height: 38px;
    }
  }
}

.action-container.action-container--paused {
  padding-top: 28px;
}

.process-status {
  position: absolute;
  z-index: 5;
  bottom: calc(100% + 8px);
  left: 0;
  right: 0;
  max-height: min(50vh, 240px);
  overflow: auto;
  overflow-wrap: anywhere;

  &:empty {
    display: none;
  }

  &:not(:empty) {
    padding: 10px 12px;
    border: 1px solid var(--mower-border);
    border-radius: calc(8px * var(--mower-corner-scale));
    corner-shape: var(--mower-corner-shape);
    color: var(--mower-text);
    background: var(--mower-surface);
  }
}

/* 右栏布局时提示只盖住左侧日志：宽度不超过 logLayout.js 的 RAIL_LOG_MIN_WIDTH。 */
.home-container--rail .process-status {
  right: auto;
  width: max-content;
  max-width: min(100%, 440px);
}

.home-container--log-right .process-status {
  left: auto;
  right: 0;
}

.home-container--log-in-rail .process-status {
  max-width: min(100%, 320px);
}

.log-bg {
  --log-rail-entry: 0;
  --log-bg-mask: linear-gradient(90deg, #000 58%, rgb(0 0 0 / calc(1 - var(--log-rail-entry))));
  content: '';
  width: calc(100% - 26% * var(--log-rail-entry));
  height: 100%;
  position: absolute;
  z-index: 0;
  top: 0;
  left: 0;
  opacity: v-bind(bg_opacity);
  background-repeat: no-repeat;
  background-size: cover;
  background-position: calc(65% - 15% * var(--log-rail-entry)) 50%;
  -webkit-mask-image: var(--log-bg-mask);
  mask-image: var(--log-bg-mask);
  pointer-events: none;
}

/* 背景显示前用 visibility 隐藏，显示时从透明淡入到当前透明度。透明度不设过渡：重新打开页面时
   v-bind 的透明度变量晚于首次样式计算写入，有过渡会先以不透明显示再暗下去。
   只改变透明度、不含位移，减弱动效时也保留，避免整张图突然亮起。 */
.log-bg--waiting {
  visibility: hidden;
}

.home-container .log-bg.log-bg--entering:not(.log-bg--waiting) {
  animation: log-bg-enter 800ms cubic-bezier(0.4, 0, 0.2, 1);
}

@keyframes log-bg-enter {
  from {
    opacity: 0;
  }
}

/* 不减弱动效时，背景淡入的同时从略大的尺寸缓缓落定，像镜头对焦后静止。 */
@keyframes log-bg-enter-settle {
  from {
    opacity: 0;
    transform: scale(1.04);
  }
}

@media (prefers-reduced-motion: no-preference) {
  .home-container .log-bg.log-bg--entering:not(.log-bg--waiting) {
    animation: log-bg-enter-settle 1100ms cubic-bezier(0.22, 1, 0.36, 1);
  }

  .log-bg {
    transition: --log-rail-entry 180ms cubic-bezier(0.32, 0.72, 0, 1);
  }

  .home-container--rail .log-bg {
    transition: --log-rail-entry var(--log-startup-reveal);
  }

  /* 动画名直接写在 animation 里：作用域样式会给关键帧名加后缀，经自定义属性引用的旧名找不到关键帧。 */
  .home-container--rail .log-bg--expand-rail {
    animation: reveal-log-rail var(--log-startup-reveal);
    transition: none;

    &.log-bg--entering:not(.log-bg--waiting) {
      animation:
        log-bg-enter-settle 1100ms cubic-bezier(0.22, 1, 0.36, 1),
        reveal-log-rail var(--log-startup-reveal);
    }
  }
}

/* 右栏布局时立绘只铺在左侧日志区，向截图和任务列表一侧渐隐。 */
.home-container--rail .log-bg {
  --log-rail-entry: 1;
}

.home-container--log-right .log-bg {
  left: auto;
  right: 0;
  --log-bg-mask: linear-gradient(270deg, #000 58%, rgb(0 0 0 / calc(1 - var(--log-rail-entry))));
  background-position: calc(35% + 15% * var(--log-rail-entry)) 50%;
}

.home-container--log-in-rail .log-bg {
  width: calc(100% - 50% * var(--log-rail-entry));
}

/* 未开始：背景保持运行时的透明度；日志区隐去；操作按钮在页面底部居中；右下角的显示选项淡出
   且不可操作。离开时按钮组由脚本从底部中央平移回左下角，其余部分淡入。 */
.home-container--idle {
  .log-pane {
    grid-column: 1;
    opacity: 0;
    visibility: hidden;
  }

  /* 工具栏与日志区重叠在第 1 列：只写跨行时，自动布局为避开重叠会新增第 2 列。 */
  .log-toolbar {
    grid-row: 1 / -1;
    grid-column: 1;
    flex-direction: column;
    align-items: center;
    gap: 0;

    &::before,
    &::after {
      content: '';
    }

    &::before {
      flex: 1 1 0;
    }

    &::after {
      flex: 0 0 clamp(20px, 6vh, 56px);
    }

    .action-container {
      flex: 0 0 auto;
    }
  }

  .log-view-controls {
    position: absolute;
    right: 0;
    bottom: 0;
    opacity: 0;
    visibility: hidden;
    transform: translateY(6px);
    pointer-events: none;
  }
}

.home-container--idle.home-container--mobile .log-view-controls {
  right: 16px;
  bottom: 12px;
}

/* 加载中或启动画面还在时：日志区、按钮和显示选项都先隐去，确定布局且启动画面淡出后
   在最终位置淡入。 */
.home-container--pending :is(.log-pane, .log-toolbar, .log-view-controls),
.home-container--booting :is(.log-pane, .log-toolbar, .log-view-controls) {
  opacity: 0;
  visibility: hidden;
}

/* 先让按钮组开始移动，日志区和显示选项稍后淡入；进入未开始状态时它们较快淡出。
   加载结束时按钮和显示选项从下方 6px 处升起淡入。 */
@media (prefers-reduced-motion: no-preference) {
  .log-pane,
  .log-view-controls {
    transition:
      opacity 320ms cubic-bezier(0.22, 1, 0.36, 1) 160ms,
      transform 320ms cubic-bezier(0.22, 1, 0.36, 1) 160ms,
      visibility 0s linear 160ms;
  }

  .home-container--idle :is(.log-pane, .log-view-controls) {
    transition:
      opacity 200ms ease-out,
      transform 200ms ease-out,
      visibility 0s linear 200ms;
  }

  .log-toolbar {
    transition:
      opacity 360ms cubic-bezier(0.22, 1, 0.36, 1) 80ms,
      transform 360ms cubic-bezier(0.22, 1, 0.36, 1) 80ms;
  }

  .home-container--pending .log-toolbar {
    transform: translateY(6px);
  }

  /* 启动画面淡出时按钮和日志区从稍低处升起，比加载中结束时的位移略大，与背景的入场相衬。 */
  .home-container--booting :is(.log-toolbar, .log-pane) {
    transform: translateY(10px);
  }
}

.db-admin-body {
  .db-admin-group {
    display: flex;
    flex-direction: column;
    gap: 4px;
    padding: 4px 0;
  }

  .db-admin-items {
    display: flex;
    flex-direction: column;
    gap: 2px;
    padding-left: 24px;
  }

  .db-admin-item {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
  }

  .db-cat-count {
    opacity: 0.55;
    font-size: 12px;
    flex-shrink: 0;
  }
}

.db-admin-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.db-maintenance {
  display: grid;
  gap: 12px;
  margin-bottom: 20px;

  p {
    margin: 0;
    color: var(--mower-text-muted);
    font-size: 12px;
    line-height: 1.65;
  }
}

.db-limit-label {
  font-size: 14px;
}

.db-limit-actions {
  display: flex;
  gap: 12px;

  .n-input-number {
    flex: 1;
    min-width: 0;
  }
}

.action-container {
  margin-bottom: 0;
  padding: 6px 0 4px;
  border-top: 0;
}

.home-container--mobile .action-container {
  gap: 8px;
  margin: 0;
  padding: 8px 0 2px;
}

.home-container {
  --lg-focus: #18a058;
  --lg-surface-top: rgba(255, 255, 255, 0.96);
  --lg-surface-bottom: rgba(249, 250, 252, 0.94);
  --lg-action-surface: #fafbfc;
  --lg-line-base: #ffffff;
  --lg-primary: #18a058;
  --lg-error: #d03050;
  --lg-warning: #f0a020;
  --lg-info: #2080f0;
  --lg-btn-shadow: inset 0 0.5px 0 rgba(255, 255, 255, 0.55), var(--mower-shadow-1);
  --lg-btn-sheen: linear-gradient(
    115deg,
    rgba(255, 255, 255, 0) 30%,
    rgba(255, 255, 255, 0.08) 47%,
    rgba(255, 255, 255, 0) 66%
  );
  --lg-btn-neutral-bg: linear-gradient(145deg, var(--lg-surface-top), var(--lg-surface-bottom));
  --lg-btn-neutral-line: rgba(24, 25, 28, 0.08);
  --lg-btn-neutral-label: #1b1c20;
  --lg-btn-primary-bg: linear-gradient(
    145deg,
    color-mix(in srgb, var(--lg-primary) 6%, var(--lg-surface-top)),
    color-mix(in srgb, var(--lg-primary) 3%, var(--lg-surface-bottom))
  );
  --lg-btn-primary-line: color-mix(in srgb, var(--lg-primary) 22%, var(--lg-line-base));
  --lg-btn-primary-label: #0e7140;
  --lg-btn-error-line: color-mix(in srgb, var(--lg-error) 22%, var(--lg-line-base));
  --lg-btn-error-label: #a5203e;
  --lg-btn-warning-bg: linear-gradient(
    145deg,
    color-mix(in srgb, var(--lg-warning) 6%, var(--lg-surface-top)),
    color-mix(in srgb, var(--lg-warning) 3%, var(--lg-surface-bottom))
  );
  --lg-btn-warning-line: color-mix(in srgb, var(--lg-warning) 22%, var(--lg-line-base));
  --lg-btn-warning-label: #8c5800;
  --lg-btn-info-line: color-mix(in srgb, var(--lg-info) 22%, var(--lg-line-base));
  --lg-btn-info-label: #135f9e;
}

html[data-mower-theme='dark'] .home-container,
html[data-window-shell-theme='dark'] .home-container {
  --lg-focus: #7fe0b0;
  --lg-surface-top: rgba(38, 40, 46, 0.96);
  --lg-surface-bottom: rgba(29, 31, 36, 0.94);
  --lg-action-surface: #24262c;
  --lg-line-base: #24262c;
  --lg-primary: #7fe0b0;
  --lg-error: #ffb3c2;
  --lg-warning: #f8d794;
  --lg-info: #b3def7;
  --lg-btn-shadow: inset 0 0.5px 0 rgba(244, 240, 229, 0.08), var(--mower-shadow-1);
  --lg-btn-sheen: linear-gradient(
    115deg,
    rgba(244, 240, 229, 0) 30%,
    rgba(244, 240, 229, 0.04) 47%,
    rgba(244, 240, 229, 0) 66%
  );
  --lg-btn-neutral-line: rgba(244, 240, 229, 0.1);
  --lg-btn-neutral-label: #f4f0e5;
  --lg-btn-primary-label: #7fe0b0;
  --lg-btn-error-label: #ffb3c2;
  --lg-btn-warning-label: #f8d794;
  --lg-btn-info-label: #b3def7;
  --log-label-weight: 500;
  --log-rule: rgb(244 240 229 / 12%);
  --log-bottom-shot-shadow: 0 1px 1px rgb(0 0 0 / 35%), 0 4px 8px -4px rgb(0 0 0 / 55%);
}

.execution-control :deep(.n-button),
.action-container :deep(.n-button:is(.add-task-action, .database-action)) {
  --lg-action-accent: var(--lg-action-surface);
  --lg-action-tint: 6%;
  --n-color: color-mix(
    in srgb,
    var(--lg-action-accent) var(--lg-action-tint),
    var(--lg-action-surface)
  );
  --n-color-hover: var(--n-color);
  --n-color-pressed: var(--n-color);
  --n-color-focus: var(--n-color);
  --n-color-disabled: var(--n-color);
  --n-text-color: var(--lg-btn-label);
  --n-text-color-hover: var(--lg-btn-label);
  --n-text-color-pressed: var(--lg-btn-label);
  --n-text-color-focus: var(--lg-btn-label);
  --n-text-color-disabled: var(--lg-btn-neutral-label);
  --n-border: var(--log-hairline) solid var(--lg-btn-line);
  --n-border-hover: var(--n-border);
  --n-border-pressed: var(--n-border);
  --n-border-focus: var(--n-border);
  --n-border-disabled: var(--log-hairline) solid var(--lg-btn-neutral-line);
  --n-border-radius: calc(10px * var(--mower-corner-scale));
  corner-shape: var(--mower-corner-shape);
  --n-height: 34px;
  --n-ripple-color: transparent;
  --n-opacity-disabled: 0.5;
  --lg-btn-label: var(--lg-btn-neutral-label);
  --lg-btn-line: var(--lg-btn-neutral-line);
  font-weight: var(--log-label-weight);
  box-shadow: var(--mower-shadow-1);
  transition:
    transform var(--log-feedback-time) var(--log-feedback-ease),
    background-color var(--log-feedback-time) var(--log-feedback-ease),
    opacity var(--log-feedback-time) var(--log-feedback-ease),
    color var(--log-feedback-time) var(--log-feedback-ease);
}

.log-view-controls :deep(.n-button),
.log-view-actions :deep(.n-button) {
  --view-toggle-ink: var(--view-control-muted);
  --n-text-color: var(--view-toggle-ink);
  --n-text-color-hover: var(--view-toggle-ink);
  --n-text-color-pressed: var(--view-toggle-ink);
  --n-text-color-focus: var(--view-toggle-ink);
  width: 32px;
  height: 32px;
  padding-inline: 0;
  box-shadow: none !important;
  border-radius: calc(6px * var(--mower-corner-scale));
  corner-shape: var(--mower-corner-shape);

  .n-button__icon {
    margin: 0;
    z-index: 1;
  }
}

.log-view-controls :deep(.n-button)::before,
.log-view-actions :deep(.n-button)::before {
  content: '';
  position: absolute;
  z-index: 0;
  top: 50%;
  left: 50%;
  width: calc(100% - 4px);
  height: calc(100% - 4px);
  border-radius: 999px;
  transform: translate(-50%, -50%);
  pointer-events: none;
}

.log-view-controls :deep(.n-button:active:not(.n-button--disabled)),
.log-view-actions :deep(.n-button:active:not(.n-button--disabled)),
.log-view-controls :deep(.n-button:hover:not(.n-button--disabled)),
.log-view-actions :deep(.n-button:hover:not(.n-button--disabled)) {
  background: transparent;
}

@media (hover: hover) and (pointer: fine) {
  .log-view-controls :deep(.n-button:hover:not(.n-button--disabled))::before,
  .log-view-actions :deep(.n-button:hover:not(.n-button--disabled))::before {
    background: var(--view-control-hover-bg);
  }
}

.log-view-controls :deep(.n-button:active:not(.n-button--disabled))::before,
.log-view-actions :deep(.n-button:active:not(.n-button--disabled))::before {
  background: var(--view-control-pressed-bg);
  transition-duration: var(--log-press-time);
}

.log-view-controls :deep(.view-toggle[aria-pressed='true']),
.log-view-actions :deep(.view-toggle[aria-pressed='true']) {
  --view-toggle-ink: var(--view-control-color);
}

.log-view-controls :deep(.n-button:focus-visible),
.log-view-actions :deep(.n-button:focus-visible) {
  outline: none !important;
}

.log-view-controls :deep(.n-button:focus-visible)::before,
.log-view-actions :deep(.n-button:focus-visible)::before {
  outline: 2px solid color-mix(in srgb, var(--view-control-color) 45%, transparent) !important;
  outline-offset: -2px;
}

.execution-control :deep(.n-button--primary-type) {
  --lg-action-accent: var(--lg-primary);
  --lg-btn-label: var(--lg-btn-primary-label);
  --lg-btn-line: var(--lg-btn-primary-line);
}

.execution-control :deep(.n-button--error-type) {
  --lg-action-accent: var(--lg-error);
  --lg-btn-label: var(--lg-btn-error-label);
  --lg-btn-line: var(--lg-btn-error-line);
}

.execution-control :deep(.n-button--warning-type),
.execution-control :deep(.halloween-start .n-button),
.action-container :deep(.n-button.add-task-action) {
  --lg-action-accent: var(--lg-warning);
  --lg-btn-label: var(--lg-btn-warning-label);
  --lg-btn-line: var(--lg-btn-warning-line);
}

.action-container :deep(.n-button.database-action) {
  --lg-action-accent: var(--lg-info);
  --lg-btn-label: var(--lg-btn-info-label);
  --lg-btn-line: var(--lg-btn-info-line);
}

.execution-control :deep(.split-dropdown > .n-button:first-child) {
  border-radius: calc(10px * var(--mower-corner-scale)) 0 0 calc(10px * var(--mower-corner-scale));
}

.execution-control :deep(.split-dropdown > .n-button:last-child) {
  border-radius: 0 calc(10px * var(--mower-corner-scale)) calc(10px * var(--mower-corner-scale)) 0;
}

/* 分体按钮由按钮组整体投影，避免右半边的阴影落在左半边上。 */
.execution-control :deep(.split-dropdown) {
  border-radius: calc(10px * var(--mower-corner-scale));
  corner-shape: var(--mower-corner-shape);
  box-shadow: var(--mower-shadow-1);
}

.execution-control :deep(.split-dropdown > .n-button) {
  box-shadow: none;
}

/* 前置图标的 SVG 四周自带约 1px 透明边，按盒子居中时图标和文字整体偏右；
   图标一侧少留 1px、文字一侧多留 1px，按钮宽度不变。 */
.execution-control :deep(.n-button:has(> .n-button__icon + .n-button__content)),
.action-container
  :deep(
    .n-button:is(.add-task-action, .database-action):has(> .n-button__icon + .n-button__content)
  ) {
  --n-padding: 0 15px 0 13px;
}

/* Naive 按钮的描边层和状态层用 border-radius: inherit 画边，形状也要随按钮本体。 */
.execution-control :deep(.n-button :is(.n-button__border, .n-button__state-border, .n-base-wave)),
.action-container
  :deep(
    .n-button:is(.add-task-action, .database-action)
      :is(.n-button__border, .n-button__state-border, .n-base-wave)
  ) {
  corner-shape: inherit;
}

.execution-control :deep(.split-dropdown > .n-button:first-child .n-button__border),
.execution-control :deep(.split-dropdown > .n-button:first-child .n-button__state-border) {
  border-right-width: 0 !important;
}

.execution-control :deep(.split-dropdown > .n-button:last-child .n-button__border),
.execution-control :deep(.split-dropdown > .n-button:last-child .n-button__state-border) {
  border-left-width: 0 !important;
}

.execution-control :deep(.split-dropdown > .n-button:last-child)::before {
  content: '';
  position: absolute;
  top: 8px;
  bottom: 8px;
  left: 0;
  width: var(--log-hairline);
  border-radius: 1px;
  background: var(--lg-btn-line);
  pointer-events: none;
}

.log-view-controls :deep(.view-options-trigger)::before {
  width: calc(100% - 8px);
  height: calc(100% - 8px);
}

@media (hover: hover) and (pointer: fine) {
  .execution-control :deep(.n-button:hover:not(.n-button--disabled):not(.n-button--loading)),
  .action-container
    :deep(
      .n-button:is(.add-task-action, .database-action):hover:not(.n-button--disabled):not(
          .n-button--loading
        )
    ) {
    --lg-action-tint: 10%;
  }
}

.execution-control :deep(.n-button:active:not(.n-button--disabled):not(.n-button--loading)),
.action-container
  :deep(
    .n-button:is(.add-task-action, .database-action):active:not(.n-button--disabled):not(
        .n-button--loading
      )
  ) {
  --lg-action-tint: 14%;
  @media (prefers-reduced-motion: no-preference) {
    transform: scale(0.98);
    transition-duration: var(--log-press-time);
  }
}

@media (prefers-reduced-motion: no-preference) {
  .log-history-link,
  .log-daily-toggle {
    transition:
      background-color var(--log-feedback-time) var(--log-feedback-ease),
      opacity var(--log-feedback-time) var(--log-feedback-ease);
  }

  .log-view-controls :deep(.n-button)::before,
  .log-view-actions :deep(.n-button)::before {
    transition: background-color var(--log-feedback-time) var(--log-feedback-ease);
  }

  .view-toggle-icon--slashed::after {
    transition: opacity var(--log-feedback-time) var(--log-feedback-ease);
  }
}

@media (prefers-reduced-motion: reduce) {
  .log-resizer::after,
  .execution-control :deep(.n-button),
  .action-container :deep(.n-button:is(.add-task-action, .database-action)) {
    transition: none;
  }
}

.execution-control :deep(.n-button:focus-visible),
.action-container :deep(.n-button:is(.add-task-action, .database-action):focus-visible) {
  outline: 2px solid var(--lg-focus) !important;
  outline-offset: 2px;
}

.execution-control :deep(.n-button--disabled),
.action-container :deep(.n-button--disabled:is(.add-task-action, .database-action)) {
  transform: none !important;
}

.execution-control :deep(.n-button--loading),
.action-container :deep(.n-button--loading:is(.add-task-action, .database-action)) {
  cursor: wait;
}
</style>

<style>
html:active-view-transition-type(mower-log) {
  view-transition-name: none;
}

.log-pane:active-view-transition-type(mower-log),
html:active-view-transition-type(mower-log) .log-pane {
  view-transition-name: mower-log-pane;
}

html:active-view-transition-type(mower-log-layout) .log-pane {
  view-transition-name: none;

  & .log {
    view-transition-name: mower-log-content;
  }

  & .log-screenshot {
    view-transition-name: mower-log-preview;
  }

  & .task-table-scroll {
    view-transition-name: mower-log-queue;
  }

  & :is(.plan-condition, .log-resizer) {
    view-transition-name: match-element;
  }
}

html:active-view-transition-type(mower-log-daily) .log-pane {
  & :is(.log, .log-screenshot, .task-table-scroll, .plan-condition, .log-resizer) {
    view-transition-name: none;
  }

  & .log-output__body {
    view-transition-name: mower-log-content;
  }

  & .daily-status:not(.daily-status--view) {
    view-transition-name: mower-log-overview;
  }
}

html:active-view-transition-type(mower-log-layout) {
  --mower-log-view-duration: 240ms;
  --mower-log-view-ease: cubic-bezier(0.2, 0.8, 0.2, 1);

  &::view-transition-group(*) {
    animation-duration: var(--mower-log-view-duration);
    animation-timing-function: var(--mower-log-view-ease);
  }

  &::view-transition-image-pair(*) {
    overflow: clip;
  }

  &::view-transition-old(*) {
    display: none;
    animation: none;
  }

  &::view-transition-new(*) {
    animation: none;
    mix-blend-mode: normal;
    height: 100%;
    object-fit: none;
    object-position: left top;
  }

  &::view-transition-new(*):only-child {
    animation: mower-log-panel-open var(--mower-log-view-duration) var(--mower-log-view-ease) both;
  }

  &::view-transition-old(*):only-child {
    display: block;
    animation: mower-log-panel-close var(--mower-log-view-duration) var(--mower-log-view-ease) both;
  }
}

html:active-view-transition-type(mower-log-collapse) {
  --mower-log-view-duration: 180ms;
  --mower-log-view-ease: cubic-bezier(0.32, 0.72, 0, 1);
}

html:active-view-transition-type(mower-log-rail) {
  &::view-transition-new(*),
  &::view-transition-old(*) {
    --log-panel-closed: inset(0 0 0 100%);
  }
}

@keyframes mower-log-panel-open {
  from {
    clip-path: var(--log-panel-closed, inset(0 0 100% 0));
  }

  to {
    clip-path: inset(0);
  }
}

@keyframes mower-log-panel-close {
  from {
    clip-path: inset(0);
  }

  to {
    clip-path: var(--log-panel-closed, inset(0 0 100% 0));
  }
}

:is(html, .log-pane):active-view-transition-type(mower-log)::view-transition {
  pointer-events: none;
}

:is(html, .log-pane):active-view-transition-type(mower-log)::view-transition-group(mower-log-pane) {
  animation-name: none;
  animation-duration: 240ms;
  animation-timing-function: cubic-bezier(0.2, 0.8, 0.2, 1);
}

html:active-view-transition-type(mower-log) .n-popover:has(.log-view-actions) {
  view-transition-name: mower-log-actions;
}

html:active-view-transition-type(mower-log)::view-transition-group(mower-log-actions) {
  z-index: 1;
  animation: none;
}

html:active-view-transition-type(mower-log)::view-transition-old(mower-log-actions) {
  display: none;
}

html:active-view-transition-type(mower-log)::view-transition-new(mower-log-actions) {
  animation: none;
  mix-blend-mode: normal;
}

.hljs-date {
  color: #f0a020 !important;
  font-weight: bold;
}

.hljs-time {
  color: #2080f0 !important;
  font-weight: bold;
}

.hljs-room {
  color: #18a058 !important;
  font-weight: bold;
}

.hljs-operator {
  color: #d03050 !important;
}

.hljs-info {
  font-weight: bold;
}

.hljs-warning {
  color: #f0a020 !important;
  font-weight: bold;
}

.hljs-error {
  color: #d03050 !important;
  font-weight: bold;
}

.hljs-scene {
  font-style: italic;
}
</style>
