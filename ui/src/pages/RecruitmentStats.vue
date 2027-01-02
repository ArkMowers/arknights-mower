<script setup>
import {
  computed,
  inject,
  nextTick,
  onMounted,
  onUnmounted,
  provide,
  reactive,
  ref,
  watch
} from 'vue'
import { NIcon } from 'naive-ui'
import ArrowBack from '@vicons/ionicons5/es/ArrowBack'
import PricetagsOutline from '@vicons/ionicons5/es/PricetagsOutline'
import RecruitFilters from '@/recruitment/RecruitFilters.vue'
import { routerKey } from 'vue-router'
import CalculatorOutline from '@vicons/ionicons5/es/CalculatorOutline'
import TimeOutline from '@vicons/ionicons5/es/TimeOutline'
import RefreshOutline from '@vicons/ionicons5/es/RefreshOutline'
import SettingsOutline from '@vicons/ionicons5/es/SettingsOutline'
import { useConfigStore } from '@/stores/config'
import { useResolvedTheme } from '@/composables/theme'
import { scrollContainerOf, smoothScrollIntoView } from '@/utils/smoothScroll'
import { shortTime } from '@/recruitment/format'
import { selectedDay } from '@/recruitment/activity'
import { createRecruitActions } from '@/recruitment/actions'
import { createRecruitmentOverview, emptyOverview } from '@/recruitment/overview'
import {
  createRecruitmentStatistics,
  statisticsParameters,
  emptyStatistics
} from '@/recruitment/statistics'
import { createRecruitmentAccount } from '@/recruitment/account'
import { createRecruitmentManual, manualDraftsKey } from '@/recruitment/manual'
import { createManualActions } from '@/recruitment/manualActions'
import RecruitDrawer from '@/recruitment/RecruitDrawer.vue'
import RecruitCommandBar from '@/recruitment/RecruitCommandBar.vue'
import RecruitOverview from '@/recruitment/RecruitOverview.vue'
import RecruitOperator from '@/recruitment/RecruitOperator.vue'
import RecruitResults from '@/recruitment/RecruitResults.vue'
import RecruitInsights from '@/recruitment/RecruitInsights.vue'
import RecruitCalculator from '@/recruitment/RecruitCalculator.vue'
import { currentSlots } from '@/recruitment/liveSlots'
import { calculatorTransition, pageTransition } from '@/recruitment/calculatorTransition'
import { stopSmoothScroll } from '@/utils/smoothScroll'
import RecruitRecords from '@/recruitment/RecruitRecords.vue'
import RecruitActivity from '@/recruitment/RecruitActivity.vue'
import RecruitRares from '@/recruitment/RecruitRares.vue'
import RecruitDay from '@/recruitment/RecruitDay.vue'
import RecruitManualPanel from '@/recruitment/RecruitManualPanel.vue'
import RecruitLedger from '@/recruitment/RecruitLedger.vue'
import RecruitReviewDetail from '@/recruitment/RecruitReviewDetail.vue'
import RecruitReview from '@/recruitment/RecruitReview.vue'
import '@/recruitment/recruit.css'

const PAGES = {
  overview: '公招统计',
  calculator: '公招计算',
  records: '招募记录',
  insights: '标签统计'
}
const RANGES = [
  { value: '7', label: '近 7 天' },
  { value: '30', label: '近 30 天' },
  { value: '90', label: '近 90 天' },
  { value: 'all', label: '全部' }
]
const SLOT_OPTIONS = [
  { value: 'all', label: '全部公招位' },
  ...[1, 2, 3, 4].map((position) => ({ value: position, label: `${position} 号位` }))
]

const axios = inject('axios')
const config = useConfigStore()
const theme = useResolvedTheme(computed(() => config.theme))
const overviewState = createRecruitmentOverview(axios)
const statsState = createRecruitmentStatistics(axios)
const accountState = createRecruitmentAccount(axios)
const manualState = createRecruitmentManual(axios)
const router = inject(routerKey, null)
const initial =
  typeof window === 'undefined' ? null : new URLSearchParams(window.location.search).get('view')
const view = ref(Object.hasOwn(PAGES, initial) ? initial : 'overview')
const pageHeading = ref(null)
const insights = ref(null)
const heading = computed(() =>
  view.value === 'insights' ? insights.value?.heading : pageHeading.value
)
const report = ref(null)
const pagePositions = new Map()
const expandedSlots = ref(initial === 'slots')
const ledgerOpen = ref(initial === 'ledger')
const topic = ref(
  initial === 'drops'
    ? 'quality'
    : ['quality', 'refresh', 'usage'].includes(initial)
      ? initial
      : 'results'
)
const tagSection = ref(initial === 'drops' ? 'drops' : 'quality')
const review = computed(() => (topic.value === 'quality' ? tagSection.value : topic.value))
const manualOpen = ref(initial === 'manual')
const range = ref('30')
const slot = ref('all')
const calculatorTags = ref([])
const calculatorSource = ref()
const calculatorRevision = ref(0)
const inner = ref(),
  commandBar = ref()
let transition, returnChoice, entrySlotKey
const carryError = ref('')
const selectedOperator = ref(null)
const tagRequest = ref(null)
const recordFocus = ref(null)
function previousPage() {
  const from = typeof window === 'undefined' ? null : window.history?.state?.recruitFrom
  return Object.hasOwn(PAGES, from) ? from : 'overview'
}
const parentView = ref(previousPage())
const selectedDate = ref(null)
const manualSlot = ref(null)
const refreshing = ref(false)
const manualActions = createManualActions(manualState, overviewState, loadStatistics)
const { editPending, checkPending } = manualActions
async function applyManual(...args) {
  await manualActions.applyManual(...args)
  await slotActions.load()
}
async function cancelManual(...args) {
  await manualActions.cancelManual(...args)
  await slotActions.load()
}
let disposed = false

const overview = overviewState.data
const slotActions = createRecruitActions(axios, overview, manualState, (checked) => {
  manualActions.review()
  if (checked) overviewState.load()
  loadStatistics()
})
const liveOffice = computed(() => {
  const office = stats.value.office
  const latest = slotActions.state.value.office
  // 操作快照明确返回空值时，统计里的旧次数已经失效。
  if (latest === null) return { ...office, latest: null }
  if (!latest || latest.observed_at <= (office?.latest?.observed_at ?? 0)) return office
  return {
    ...office,
    latest: {
      ...latest,
      estimated_cycle_seconds:
        latest.capacity === office?.latest?.capacity
          ? office?.latest?.estimated_cycle_seconds
          : null
    }
  }
})
const stats = statsState.data
const account = accountState.data
// 首次读取账号时公招位可能已经可以操作。仅在切换账号后清空卡片里的选择。
const initialAccount = account.value
const boardVersion = ref(0)
watch(account, (next, previous) => {
  if (previous !== initialAccount && next.binding?.account_key !== previous.binding?.account_key) {
    boardVersion.value++
    calculatorTags.value = []
    calculatorSource.value = undefined
    calculatorRevision.value++
  }
})
const manual = manualState.data
const manualItems = computed(() => manual.value.items)
const calculatorSlots = computed(() =>
  currentSlots(overview.value, manualItems.value).map((row) => ({
    ...row,
    editable: row.editable && !slotActions.state.value.actions?.some((a) => a.slot === row.slot)
  }))
)

// 切换视图时保留未提交的选择。已入队或已过期的标签组不再使用草稿。
const manualDrafts = reactive({})
provide(manualDraftsKey, manualDrafts)
watch(manualItems, (items) => {
  const active = new Set(
    items.filter((item) => item.status === 'awaiting_choice').map((item) => item.id)
  )
  for (const id of Object.keys(manualDrafts)) {
    if (!active.has(Number(id))) delete manualDrafts[id]
  }
})
const selectedManualItems = computed(() =>
  manualItems.value.filter((item) => item.slot === manualSlot.value)
)
const selectedFeedback = computed(() => manualActions.forSlot(manualSlot.value))
const statsLoading = computed(() => statsState.loading.value && !statsState.loaded.value)
const statsError = statsState.error
const retained = computed(
  () => statsState.loaded.value && (statsState.loading.value || Boolean(statsError.value))
)
const statsScope = computed(() => {
  const filters = stats.value.filters || {}
  if (!statsState.loaded.value) return statsError.value ? '读取失败' : '正在读取公招统计…'
  const slotLabel = filters.slot ? `${filters.slot} 号位` : '全部公招位'
  if (filters.start == null && filters.end == null) return `全部历史 · ${slotLabel}`
  const days = Math.round((filters.end - filters.start) / 86400)
  return `近 ${days} 天 · ${slotLabel}`
})
const reportPeriod = computed(() => {
  const { start, end } = stats.value.filters || {}
  return Number.isFinite(start) && Number.isFinite(end)
    ? `${shortTime(start)} 至 ${shortTime(end)}（北京时间）`
    : '按北京时间统计'
})
const day = computed(() => selectedDay(stats.value.daily.days, selectedDate.value))
const showReport = computed(() => {
  const { coverage, summary, office, daily, slot_usage } = stats.value
  return Boolean(
    coverage.event_count ||
    summary.tag_groups ||
    summary.starts ||
    summary.results ||
    daily.days.some((row) => row.starts || row.results || row.tag_groups || row.refreshes) ||
    slot_usage?.total?.observed_seconds ||
    office?.coverage?.observations
  )
})
function showSection(id, child = null) {
  nextTick(() => {
    const root = report.value?.querySelector('#' + id)
    const section = child ? root?.querySelector(child) || root : root
    if (!section) return
    smoothScrollIntoView(section)
    if (child && section !== root) section.tabIndex = -1
    section.focus({ preventScroll: true })
  })
}

function displayPage(key) {
  if (view.value === key || !Object.hasOwn(PAGES, key)) return
  transition?.cancel()
  const calculator =
    (view.value === 'overview' && key === 'calculator') ||
    (view.value === 'calculator' && key === 'overview')
  const home = key === 'overview'
  const destination =
    calculator &&
    calculatorSlots.value.find((r) => r.key === (home ? calculatorSource.value : entrySlotKey))
      ?.slot
  const carried = home && returnChoice
  const backward = key === parentView.value || home
  transition = calculator
    ? calculatorTransition(inner.value, home, destination, carried?.from)
    : pageTransition(inner.value, backward)
  entrySlotKey = undefined
  returnChoice = undefined
  if (view.value === 'overview') commandBar.value?.leaveBoard()
  if (carried) commandBar.value?.resumeChoice(carried)
  carryError.value = ''
  const container = heading.value && scrollContainerOf(heading.value)
  if (container)
    pagePositions.set(view.value, { top: container.scrollTop, focus: document.activeElement })
  view.value = key
  nextTick(() => {
    if (!container || disposed || view.value !== key) return
    const saved = pagePositions.get(key)
    stopSmoothScroll(container)
    container.scrollTop = saved?.top || 0
    const slotButton =
      carried &&
      inner.value?.querySelector('.slot-focus .submit:enabled, .slot-focus .choices button:enabled')
    if (slotButton)
      slotButton.closest('.slot-focus').scrollIntoView({ block: 'nearest', behavior: 'instant' })
    const target = slotButton || (saved?.focus?.isConnected ? saved.focus : heading.value)
    target?.focus({ preventScroll: true })
    const active = transition
    active?.start().then(() => {
      if (active === transition) transition = null
    })
  })
}

// 路由只承载需要整页阅读的工具。选择日期、干员和公招位时留在报表里。
function goBack(key = parentView.value) {
  if (router && window.history.state?.recruitFrom === key) router.back()
  else selectView(key)
}

function selectView(key) {
  if (!Object.hasOwn(PAGES, key) || key === view.value) return
  if (view.value === 'overview') {
    closeOperator()
    closeSlots()
    ledgerOpen.value = false
  }
  if (router) {
    const { path, query, hash } = router.currentRoute.value
    const route = { path, hash, query: { ...query, view: key }, state: { recruitFrom: view.value } }
    if (key === 'overview') {
      if (window.history.state?.recruitFrom === 'overview') router.back()
      else router.replace({ ...route, state: { recruitFrom: null } })
    } else router.push(route)
    return
  }
  parentView.value = key === parentView.value || key === 'overview' ? 'overview' : view.value
  displayPage(key)
  if (typeof window !== 'undefined') {
    const url = new URL(window.location.href)
    url.searchParams.set('view', key)
    window.history.replaceState(window.history.state, '', url)
  }
}
if (router) {
  const path = router.currentRoute.value.path
  watch(router.currentRoute, (route) => {
    if (route.path !== path) return
    parentView.value = previousPage()
    const requested = route.query.view
    displayPage(Object.hasOwn(PAGES, requested) ? requested : 'overview')
  })
}

function updateCalculator(tags, key) {
  carryError.value = ''
  calculatorTags.value = [...tags]
  calculatorSource.value = key
}
function carryChoice(choice) {
  if (!commandBar.value?.canCarry(choice)) {
    carryError.value = choice.slot + ' 号位已更新，请重新选择公招位'
    return
  }
  returnChoice = choice
  goBack('overview')
}
function openCalculator(tags = [], key) {
  entrySlotKey = key
  if (Array.isArray(tags) && tags.length) {
    updateCalculator(tags, key)
    calculatorRevision.value++
    pagePositions.delete('calculator')
  }
  selectView('calculator')
}

function openSlots() {
  showSection('rc-current', '.office-summary')
}
function closePending() {
  manualOpen.value = false
  manualSlot.value = null
}
function closeSlots() {
  closePending()
  expandedSlots.value = false
}
function openPending(slotNumber) {
  const fromRecords = view.value === 'records'
  if (!fromRecords && manualOpen.value && manualSlot.value === slotNumber) {
    closePending()
    return
  }
  manualOpen.value = true
  manualSlot.value = slotNumber
  if (fromRecords) {
    expandedSlots.value = false
    pagePositions.delete('overview')
    selectView('overview')
  }
}

function openRecords(focus = null) {
  if (focus || recordFocus.value) pagePositions.delete('records')
  recordFocus.value = focus
    ? { ...focus, scope: statsScope.value, filters: stats.value.filters }
    : null
  selectView('records')
}

const dayOperator = ref(null)
watch(day, () => {
  dayOperator.value = null
})
watch(stats, () => selectOperator(null))

function openOperator(op) {
  selectedOperator.value = null
  dayOperator.value = op
}

function closeOperator() {
  selectedOperator.value = null
  dayOperator.value = null
}

function selectOperator(op) {
  dayOperator.value = null
  selectedOperator.value = op
}
function openResults() {
  topic.value = 'results'
  selectOperator(null)
  showSection('rc-hires')
}

function openInsights(tag = null) {
  tagRequest.value = { tag }
  pagePositions.delete('insights')
  selectView('insights')
}

function openLedger() {
  closeOperator()
  topic.value = 'results'
  ledgerOpen.value = true
}

function loadStatistics() {
  return statsState.load(statisticsParameters(range.value, slot.value))
}
async function load() {
  if (disposed) return
  await Promise.all([
    overviewState.load(),
    manualState.load(),
    accountState.load(),
    loadStatistics()
  ])
  if (!disposed) await slotActions.load()
}

function showAll() {
  slot.value = 'all'
  range.value = 'all'
  loadStatistics()
}

async function refreshAll() {
  if (disposed || refreshing.value) return
  refreshing.value = true
  try {
    await load()
    manualActions.review()
  } finally {
    refreshing.value = false
  }
}

function selectRange(value) {
  if (!RANGES.some((item) => item.value === value) || range.value === value) return
  range.value = value
  loadStatistics()
}

function selectSlot(value) {
  if (slot.value === value || !SLOT_OPTIONS.some((item) => item.value === value)) return
  slot.value = value
  loadStatistics()
}

function resetPending() {
  manualActions.reset()
  manualState.reset()
  slotActions.reset()
  manualSlot.value = null
  manualOpen.value = false
  for (const key of Object.keys(manualDrafts)) delete manualDrafts[key]
}

function reloadAccount() {
  resetPending()
  // 历史记录跨账号保留。重新读取期间不能把上个账号的公招位和凭证记到新账号。
  overview.value = { ...emptyOverview(), recent_events: overview.value.recent_events }
  stats.value = { ...stats.value, rewards: null, office: emptyStatistics().office }
  return load()
}

async function bindAccount(accountKey) {
  if (await accountState.bind(accountKey)) await reloadAccount()
}

async function clearAccount() {
  if (await accountState.clear()) await reloadAccount()
}

onMounted(async () => {
  await load()
  if (disposed || view.value !== 'overview') return
  if (manualOpen.value && !manualSlot.value) manualSlot.value = manualItems.value[0]?.slot ?? null
  if (initial === 'results') showSection('rc-hires')
})

onUnmounted(() => {
  transition?.cancel()
  disposed = true
  manualActions.reset()
  overviewState.dispose()
  statsState.dispose()
  accountState.dispose()
  manualState.dispose()
  slotActions.dispose()
})
</script>

<template>
  <div class="rc-page" :class="{ 'rc-fitted': view === 'records' || view === 'calculator' }">
    <div ref="inner" class="rc-inner">
      <header
        v-if="view !== 'insights'"
        class="report-heading"
        :class="{ 'records-heading': view === 'records' }"
      >
        <h1 v-if="view === 'overview'" ref="pageHeading" tabindex="-1">{{ PAGES.overview }}</h1>
        <nav v-else class="report-path" aria-label="面包屑">
          <button
            type="button"
            class="rc-link report-back"
            :aria-label="'返回' + PAGES[parentView]"
            @click="goBack()"
          >
            <svg
              v-if="view === 'records'"
              viewBox="0 0 24 24"
              fill="none"
              width="19"
              height="19"
              stroke="currentColor"
              stroke-width="2"
              stroke-linecap="round"
              stroke-linejoin="round"
              aria-hidden="true"
            >
              <path d="M20 12H4m7-7-7 7 7 7" />
            </svg>
            <ArrowBack v-else width="21" height="21" aria-hidden="true" />
          </button>
          <button type="button" class="rc-link" @click="goBack('overview')">
            {{ PAGES.overview }}
          </button>
          <span aria-hidden="true">/</span>
          <template v-if="parentView !== 'overview' && parentView !== view">
            <button type="button" class="rc-link" @click="goBack()">{{ PAGES[parentView] }}</button>
            <span aria-hidden="true">/</span>
          </template>
          <h1 ref="pageHeading" tabindex="-1" aria-current="page">{{ PAGES[view] }}</h1>
        </nav>
        <span
          v-if="view === 'overview' && shortTime(overview.generated_at)"
          class="rc-note report-read"
          >上次读取 {{ shortTime(overview.generated_at) }}</span
        >
        <div v-if="view === 'overview'" class="report-actions">
          <button type="button" class="rc-icon-button" @click="openInsights()">
            <n-icon :component="PricetagsOutline" aria-hidden="true" />标签统计
          </button>
          <button type="button" class="rc-icon-button" @click="openCalculator()">
            <n-icon :component="CalculatorOutline" aria-hidden="true" />公招计算
          </button>
          <button
            type="button"
            class="rc-icon-button"
            data-tip="查看所有时段和公招位的记录"
            @click="openRecords()"
          >
            <n-icon :component="TimeOutline" aria-hidden="true" />招募记录
          </button>
          <button
            type="button"
            class="rc-icon-button report-refresh settings"
            data-tip="打开公招设置"
            aria-label="打开公招设置"
            :aria-expanded="!!commandBar?.settingsOpen"
            @click="commandBar.openSettings($event)"
          >
            <n-icon :component="SettingsOutline" aria-hidden="true" />
          </button>
          <button
            type="button"
            class="rc-icon-button report-refresh"
            data-tip="重新读取已保存的公招数据"
            aria-label="重新读取公招数据"
            :disabled="refreshing"
            :aria-busy="refreshing"
            @click="refreshAll"
          >
            <n-icon :component="RefreshOutline" aria-hidden="true" />
          </button>
        </div>
      </header>

      <div
        v-if="overviewState.error.value || manualState.error.value"
        class="rc-error-strip"
        role="alert"
      >
        <span v-if="overviewState.error.value">{{ overviewState.error.value }}</span>
        <span v-if="manualState.error.value">{{ manualState.error.value }}</span>
        <button type="button" class="rc-link" @click="refreshAll">重新读取</button>
      </div>

      <div ref="report" v-show="view === 'overview'" class="report">
        <RecruitCommandBar
          ref="commandBar"
          :active="view === 'overview'"
          @calculate="openCalculator($event.tags, $event.key)"
          :key="boardVersion"
          id="rc-current"
          tabindex="-1"
          class="report__now"
          :overview="overview"
          :inventory="stats.inventory"
          :stats-loading="statsLoading"
          :office="liveOffice"
          :commands="slotActions.state.value"
          :command-error="slotActions.error.value"
          :submitting="slotActions.saving.value"
          @command="slotActions.load"
          :settings="config"
          :manual-items="manualItems"
          :active-slot="manualSlot"
          :saving="manualState.saving.value"
          :feedback-for="manualActions.forSlot"
          @choose="applyManual"
          @cancel-order="cancelManual"
          @change-choice="editPending"
          :expanded="expandedSlots || manualOpen"
          :loading="overviewState.loading.value && !overviewState.loaded.value"
          @open-pending="openPending"
        />
        <RecruitDrawer
          :show="manualOpen || expandedSlots"
          :width="800"
          :title="manualOpen ? '手动招募' : '公招位与支援机械潜能'"
          @close="closeSlots"
        >
          <div v-if="manualOpen" class="report-manual rc-reveal" tabindex="-1">
            <RecruitManualPanel
              v-if="selectedManualItems.length || selectedFeedback"
              :items="selectedManualItems"
              :pool-roster="overview.base?.pool_roster || {}"
              :saving="manualState.saving.value"
              :choosing-id="manualState.choosingId.value"
              :feedback="selectedFeedback"
              @choose="applyManual"
              @edit="editPending"
              @refresh="checkPending"
              :refreshing="manualState.loading.value || overviewState.loading.value"
              @cancel="cancelManual"
              @close="closePending"
            />
            <p v-else class="rc-empty" role="status">
              {{ manualState.loading.value ? '正在读取待处理的标签…' : '暂无待处理的标签' }}
              <button class="rc-link" type="button" @click="closePending">收起</button>
            </p>
          </div>
          <RecruitOverview
            v-else
            class="report-slots rc-reveal"
            :overview="overview"
            :stats="stats"
            :manual="manual"
            :overview-loading="overviewState.loading.value && !overviewState.loaded.value"
            @switch-view="openRecords()"
            @open-pending="openPending"
            @open-calculator="openCalculator"
          />
        </RecruitDrawer>

        <section class="report-history" aria-labelledby="trend-title">
          <div class="report-toolbar">
            <div class="report-caption">
              <h2 id="trend-title">历史统计</h2>
              <span
                class="rc-note report-period-label"
                v-if="statsState.loaded.value"
                role="status"
              >
                <span v-if="retained && !statsError" class="report-updating rc-reveal"
                  >正在更新<span class="rc-sr">，当前显示{{ statsScope }}</span></span
                >
                <span v-else :key="reportPeriod" class="rc-reveal">{{ reportPeriod }}</span>
              </span>
            </div>
            <RecruitFilters
              :range="range"
              :selected-slot="slot"
              :ranges="RANGES"
              :options="SLOT_OPTIONS"
              @range="selectRange"
              @slot="selectSlot"
            />
          </div>
          <div v-if="statsError" class="rc-error-strip" role="alert">
            {{ statsError }}
            <span v-if="retained">仍显示上次读取的数据（{{ statsScope }}）</span>
            <button type="button" class="rc-link" @click="loadStatistics">重试</button>
          </div>
          <div
            class="report-paper rc-panel"
            :aria-busy="statsState.loading.value"
            v-if="statsLoading || showReport || statsState.loaded.value"
          >
            <div v-if="statsLoading || showReport" class="report-history__body">
              <RecruitActivity
                v-model:topic="topic"
                :dark="theme === 'dark'"
                :stats="stats"
                :busy="statsLoading"
                :date="day?.date"
                @update:date="selectedDate = $event"
              />
              <p v-if="day && stats.daily.truncated" class="report-truncated rc-note">
                图表只显示最近 {{ stats.daily.days.length }} 天，合计按所选范围计算
              </p>
              <RecruitDay
                v-if="day"
                :stats="stats"
                :day="day"
                @change-date="selectedDate = $event"
                :operator="dayOperator"
                @operator="openOperator"
                @simulate-tags="openCalculator"
                :active="view === 'overview'"
                @refresh="loadStatistics"
              />
              <div v-else-if="statsLoading" class="rc-skeleton report-placeholder" />
              <RecruitDrawer :show="!!dayOperator" title="干员招募记录" @close="closeOperator">
                <RecruitOperator
                  v-if="dayOperator"
                  :key="dayOperator.event_id || dayOperator.name"
                  id="rc-day-profile"
                  tabindex="-1"
                  :stats="stats"
                  :operator="dayOperator"
                  @ledger="openLedger"
                  @records="openRecords({ kind: 'results', name: dayOperator.name })"
                />
              </RecruitDrawer>
            </div>
            <div v-else-if="!statsError" class="report-empty">
              <h3>所选范围内暂无招募记录</h3>
              <p>Mower 检查公招位后，识别到的标签和招募结果会显示在这里。</p>
              <button
                v-if="range !== 'all' || slot !== 'all'"
                type="button"
                class="rc-link"
                @click="showAll"
              >
                查看全部历史
              </button>
              <button v-else type="button" class="rc-link" @click="openRecords()">
                查看招募记录
              </button>
            </div>

            <div v-if="statsState.loaded.value" :key="topic" class="report-topic rc-reveal">
              <template v-if="!showReport || topic === 'results'">
                <RecruitResults
                  v-if="showReport"
                  id="rc-hires"
                  tabindex="-1"
                  :stats="stats"
                  :operator="selectedOperator"
                  @update:operator="selectOperator"
                  @ledger="openLedger"
                  @close-profile="closeOperator"
                  @records="openRecords"
                />

                <RecruitLedger
                  id="rc-ledger"
                  tabindex="-1"
                  :stats="stats"
                  v-model:expanded="ledgerOpen"
                  :account="account"
                  :account-loading="accountState.loading.value"
                  :account-error="accountState.error.value"
                  @bind-account="bindAccount"
                  @clear-account="clearAccount"
                />
              </template>
              <template v-else>
                <template v-if="topic === 'quality'">
                  <RecruitRares :stats="stats" @details="openInsights" />
                  <RecruitReview
                    :stats="stats"
                    :selected="tagSection"
                    @open="tagSection = $event"
                  />
                </template>
                <RecruitReviewDetail
                  :key="review"
                  class="rc-reveal"
                  :stats="stats"
                  :section="review"
                  @slots="openSlots"
                  @hires="openResults"
                  @tag="openInsights"
                  @simulate-tags="openCalculator"
                />
              </template>
            </div>
          </div>
        </section>
        <p v-if="statsState.loaded.value" class="report-note">
          Mower 未运行时，手动招募和加急操作可能没有记录。
        </p>
      </div>
      <p v-if="carryError" class="rc-error-strip" role="alert">{{ carryError }}</p>
      <KeepAlive>
        <RecruitInsights
          v-if="view === 'insights'"
          :stats="stats"
          ref="insights"
          :overview="overview"
          :tag-request="tagRequest"
          :range="range"
          :selected-slot="slot"
          :ranges="RANGES"
          :options="SLOT_OPTIONS"
          :updating="retained && !statsError"
          @back="goBack('overview')"
          @range="selectRange"
          @slot="selectSlot"
          :dark="theme === 'dark'"
          :loading="statsLoading"
          :error="statsError"
          :scope="statsScope"
          @retry="loadStatistics"
          @records="openRecords"
          @open-calculator="openCalculator"
        />
        <RecruitCalculator
          v-else-if="view === 'calculator'"
          :initial-tags="calculatorTags"
          :initial-key="calculatorSource"
          :revision="calculatorRevision"
          :dark="theme === 'dark'"
          @update:tags="updateCalculator"
          @carry="carryChoice"
          :slots="calculatorSlots"
          :pool-roster="overview.base?.pool_roster || {}"
        />
        <RecruitRecords
          v-else-if="view === 'records'"
          v-model:focus="recordFocus"
          :dark="theme === 'dark'"
          :overview="overview"
          :loading="overviewState.loading.value && !overviewState.loaded.value"
        />
      </KeepAlive>
    </div>
  </div>
</template>

<style scoped>
.report-heading,
.report-toolbar,
.report-actions {
  display: flex;
  align-items: center;
  gap: 10px;
}
.report-heading {
  flex-wrap: wrap;
  gap: 8px 16px;
}
.report-heading h1 {
  font-size: 26px;
  letter-spacing: -0.02em;
  font-weight: 670;
  line-height: 36px;
  margin: 0;
  outline: none;
}
.report-path {
  display: flex;
  align-items: center;
  gap: clamp(8px, 1.4cqi, 14px);
  white-space: nowrap;
}
.report-path > span {
  color: var(--rc-faint);
  font-size: 16px;
}
.report-path .rc-link {
  min-height: 36px;
  font-size: 15px;
  color: var(--rc-muted);
  transition: color 150ms var(--rc-ease);
}
.report-path .rc-link:is(:hover, :focus-visible) {
  color: var(--rc-accent-ink);
}
.report-path .report-back {
  justify-content: center;
  width: 36px;
  margin-inline: -7px;
}
.records-heading .report-path {
  gap: 12px;
  padding-left: 3px;
  font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', 'Microsoft YaHei', sans-serif;
}
.records-heading .report-path h1 {
  font-size: 23px;
  font-weight: 720;
  line-height: 1.4;
  letter-spacing: -0.5px;
}
.records-heading .report-path .rc-link,
.records-heading .report-path > span {
  font-size: 15px;
}
.records-heading .report-path .rc-link {
  min-height: 32px;
}
.records-heading .report-path .report-back {
  width: 35px;
  margin-inline: -8px -10px;
}
@container recruit-page (max-width: 410px) {
  .records-heading .report-path:has(> .rc-link:nth-of-type(3)) {
    gap: 6px;
  }
  .records-heading .report-path:has(> .rc-link:nth-of-type(3)) .report-back {
    margin-right: -5px;
  }
}
@media (prefers-reduced-motion: no-preference) {
  .report-back svg {
    transition: transform 240ms var(--rc-ease);
  }
  .report-back:hover svg {
    transform: translateX(-2px);
  }
}
.report-actions {
  margin-left: auto;
}
.report-toolbar {
  padding: 6px 2px 14px;
  flex-wrap: wrap;
  justify-content: space-between;
}
.report-caption {
  display: flex;
  align-items: center;
  min-width: 0;
  flex: 1 1 335px;
  gap: 6px 12px;
}
.report-toolbar h2 {
  font-size: 17px;
  margin: 0;
  font-weight: 650;
}
.report {
  display: flex;
  flex-direction: column;
  gap: var(--rc-gap);
  min-width: 0;
}
.report > *,
.report-topic > * {
  outline: none;
  scroll-margin-top: 14px;
}
.report-paper {
  overflow: clip;
  padding-top: 10px;
}
.report-truncated {
  text-align: right;
  padding: 0 var(--rc-panel-pad) 10px;
  margin: 0;
}
.report-topic {
  padding-block: 8px;
}
.report-topic > :deep(.rc-panel),
.report-topic :deep(.rc-group) {
  border: none;
  border-radius: 0;
  box-shadow: none;
}
.report-topic :deep(.rc-cells > *) {
  box-shadow: none;
}
.report-placeholder {
  height: 170px;
}
@container recruit-page (max-width:930px) {
  .report-placeholder {
    height: 210px;
  }
}
@container recruit-page (max-width:625px) {
  .report-placeholder {
    height: 338px;
  }
}
.report-empty {
  text-align: center;
  padding: 52px var(--rc-panel-pad);
}
.report-empty h3 {
  font-size: 19px;
  margin: 0;
}
.report-empty p,
.report-note,
.report-read {
  color: var(--rc-muted);
  font-size: 13px;
}
.report-note {
  margin: 0 3px;
}
.report-caption h2 {
  flex: none;
}
.report-period-label {
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.report-updating {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  vertical-align: middle;
}
.report-updating::before {
  content: '';
  width: 12px;
  height: 12px;
  border: 2px solid var(--rc-line);
  border-top-color: var(--rc-accent);
  border-radius: 50%;
  animation: turn 760ms linear infinite;
}
.report-paper[aria-busy='true'] {
  cursor: progress;
}

.report-history .rc-error-strip {
  margin: 12px var(--rc-panel-pad);
}
.report-actions .report-refresh {
  padding: 0;
  width: 36px;
}
.report-refresh[aria-busy='true'] .n-icon {
  animation: turn 850ms var(--rc-ease) infinite;
}
@keyframes turn {
  to {
    transform: rotate(360deg);
  }
}
@container recruit-page (max-width: 989px) {
  .report-read {
    display: none;
  }
}
@container recruit-page (max-width: 570px) {
  .report-path .rc-link {
    min-height: 30px;
    font-size: 14px;
  }
  .report-heading h1 {
    font-size: 21px;
    line-height: 30px;
  }
  .report-heading {
    gap: 12px;
  }
  .report-actions {
    gap: 6px;
  }
  .report-actions .rc-icon-button {
    min-height: 32px;
    padding: 0 10px;
    font-size: 12px;
    gap: 5px;
  }
  .report-actions .rc-icon-button .n-icon {
    font-size: 15px;
  }
  .report-actions .report-refresh {
    width: 32px;
  }
  .report-toolbar {
    padding: 0 0 12px;
    gap: 8px;
  }
  .report-caption > .rc-note {
    font-size: 12px;
  }
  .report-toolbar h2 {
    font-size: 16px;
  }
}
@container recruit-page (max-width: 355px) {
  .report-actions .rc-icon-button:not(.report-refresh) .n-icon {
    display: none;
  }
  .report-actions .rc-icon-button {
    padding-inline: 8px;
  }
}
.report-actions {
  flex-wrap: wrap;
}
.report-actions .settings {
  text-decoration: none;
}
@container recruit-page (max-width:485px) {
  .report-actions {
    width: 100%;
    gap: 2px;
    justify-content: space-between;
  }
  .report-actions .rc-icon-button {
    padding-inline: 4px;
  }
  .report-actions .rc-icon-button:not(.report-refresh) .n-icon {
    display: none;
  }
  .report-actions .report-refresh {
    width: 30px;
  }
}
</style>
