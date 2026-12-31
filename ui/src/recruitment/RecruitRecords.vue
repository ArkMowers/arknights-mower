<script setup>
import {
  computed,
  inject,
  onMounted,
  onUnmounted,
  onActivated,
  onDeactivated,
  ref,
  watch,
  nextTick
} from 'vue'
import { createRecruitmentEvents, EVENT_PAGE_SIZE, mergeEvents } from './events'
import { recordItems, recordVisits } from './recordTimeline'
import RecruitRecordDeck from './RecruitRecordDeck.vue'
import './recruitRecords.css'

const FIRST_PAGE = 20
const MAX_INITIAL = 80
const RECENT_SECONDS = 3 * 24 * 60 * 60
const STEP = 30
const props = defineProps({
  dark: Boolean,
  focus: { type: Object, default: null },
  overview: {
    type: Object,
    default: () => ({ generated_at: null, slots: [], recent_events: [] })
  },
  loading: { type: Boolean, default: false }
})

const emit = defineEmits(['update:focus'])

const axios = inject('axios', null)
const events = axios ? createRecruitmentEvents(axios, { limit: 200 }) : null
// 相关记录会按类型和范围跳过其他事件，不能复用完整记录的翻页游标。
const scoped = axios ? createRecruitmentEvents(axios, { limit: 200 }) : null
const source = computed(() => (props.focus ? scoped : events))
const filter = ref('important')
const visibleLimit = ref(null)

const FILTERS = [
  { value: 'important', label: '重点' },
  { value: 'results', label: '获得干员' },
  { value: 'starts', label: '开始招募' },
  { value: 'tags', label: '标签' },
  { value: 'refresh', label: '刷新' },
  { value: 'all', label: '全部' }
]

const recentEvents = computed(() =>
  Array.isArray(props.overview?.recent_events) ? props.overview.recent_events : []
)
const olderEvents = computed(() => source.value?.data.value || [])
const allEvents = computed(() => mergeEvents(recentEvents.value, olderEvents.value))
const historyBoundary = computed(() => (allEvents.value.length ? allEvents.value.at(-1).id : null))

const single = ref(false)
const displayItems = computed(() => recordItems(allEvents.value, filter.value, props.focus))
const cutoff = computed(() => props.overview.generated_at - RECENT_SECONDS)
const initialLimit = computed(() => {
  if (props.focus || !props.overview.generated_at) return FIRST_PAGE
  const recent = displayItems.value.filter((item) => item.row.occurred_at >= cutoff.value)
  return Math.min(MAX_INITIAL, Math.max(FIRST_PAGE, recent.length))
})
const visits = computed(() =>
  recordVisits(
    displayItems.value,
    visibleLimit.value ?? initialLimit.value,
    props.focus?.kind || filter.value
  )
)
const shown = computed(() => visits.value.reduce((n, visit) => n + visit.entries.length, 0))
const hiddenCount = computed(() => displayItems.value.length - shown.value)
const eventsLoading = computed(() => source.value?.loading.value || false)

const eventsError = computed(() => source.value?.error.value || '')
const timelineLoading = computed(
  () =>
    (props.loading && allEvents.value.length === 0) || (eventsLoading.value && !visits.value.length)
)

const canLoadMore = computed(() => {
  if (hiddenCount.value > 0) return true
  if (!source.value || historyBoundary.value === null || source.value.olderExhausted.value)
    return false
  return source.value.loaded.value || recentEvents.value.length >= EVENT_PAGE_SIZE
})

const totalText = computed(() =>
  hiddenCount.value
    ? '已显示 ' + shown.value + ' / ' + displayItems.value.length + ' 条'
    : '已显示 ' + shown.value + ' 条'
)
const filters = ref(null)
const picker = ref(null)
const open = ref(false)
const filterLabel = computed(() => FILTERS.find((f) => f.value === filter.value)?.label)

function closeMenu() {
  if (!open.value) return
  open.value = false
  picker.value?.focus({ preventScroll: true })
}
async function openMenu() {
  open.value = true
  await nextTick()
  filters.value?.querySelector('button[aria-pressed=true]')?.focus({ preventScroll: true })
}
function outside(e) {
  if (!filters.value?.contains(e.target)) open.value = false
}
watch(open, (visible) => {
  if (visible) document.addEventListener('pointerdown', outside)
  else document.removeEventListener('pointerdown', outside)
})
const active = ref(false)
onActivated(() => {
  active.value = true
})
onDeactivated(() => {
  active.value = false
  open.value = false
})
function readFocused() {
  scoped?.reset()
  single.value = false
  open.value = false
  visibleLimit.value = null
  if (props.focus && canLoadMore.value && !hiddenCount.value) loadMore()
}
onMounted(() => {
  readFocused()
  active.value = true
})
watch(() => props.focus, readFocused)

// 总览只带最近一页原始事件。仅补读一次，后续由用户按需加载。
function fillRecent() {
  if (!events || props.focus || !props.overview.generated_at || visibleLimit.value != null) return
  if (
    events.loading.value ||
    events.loaded.value ||
    events.olderExhausted.value ||
    events.error.value
  )
    return
  if (
    recentEvents.value.length < EVENT_PAGE_SIZE ||
    allEvents.value.at(-1)?.occurred_at <= cutoff.value
  )
    return
  return events.loadOlder(historyBoundary.value)
}
watch([active, recentEvents, () => props.focus], () => {
  if (active.value) fillRecent()
})

function selectFilter(value) {
  closeMenu()
  if (props.focus) emit('update:focus', null)
  else if (value === filter.value) return
  filter.value = value
  visibleLimit.value = null
}

async function loadMore() {
  if (hiddenCount.value > 0) {
    visibleLimit.value = shown.value + STEP
    return true
  }
  const reader = source.value
  if (!reader || reader.loading.value || historyBoundary.value === null) return false
  const params = {}
  if (props.focus) {
    params.kind = props.focus.kind === 'tags' ? 'tags_observed' : 'result_observed'
    const { start, end, slot } = props.focus.filters || {}
    if (slot) params.slot = slot
    if (start != null) params.start = start
    if (end != null) params.end = end
  }
  const nextLimit = shown.value + STEP
  const selectedFilter = filter.value
  const loaded = await reader.loadOlder(historyBoundary.value, params)
  if (loaded && source.value === reader && selectedFilter === filter.value)
    visibleLimit.value = nextLimit
  return loaded
}

onUnmounted(() => {
  document.removeEventListener('pointerdown', outside)
  events?.dispose()
  scoped?.dispose()
})

defineExpose({
  filter,
  displayItems,
  visits,
  allEvents,
  canLoadMore,
  events,
  selectFilter,
  loadMore
})
</script>
<template>
  <div class="rc-records" :class="{ 'is-dark': dark }">
    <div v-if="focus" class="rh-context">
      <h2>相关记录</h2>
      <strong>{{ focus.name }}</strong><span>{{ focus.scope }}</span>
      <button class="rh-link" type="button" @click="selectFilter('all')">清除筛选</button>
    </div>
    <section class="rh-paper" aria-label="招募记录">
      <header>
        <nav aria-label="记录视图" :data-mode="Number(single)">
          <button type="button" :aria-pressed="!single" @click="single = false">按时间</button>
          <button type="button" :aria-pressed="single" @click="single = true">按公招位</button>
        </nav>
        <div
          v-if="!focus"
          ref="filters"
          class="rh-filters"
          @keydown.esc="closeMenu"
          @focusout="
            (e) => {
              if (!filters.contains(e.relatedTarget)) open = false
            }
          "
        >
          <button
            type="button"
            ref="picker"
            class="rh-picker"
            :aria-expanded="open"
            aria-controls="rh-types"
            :aria-label="'记录类型，' + filterLabel"
            @click="open = !open"
            @keydown.down.prevent="openMenu"
          >
            <span>{{ filterLabel }}</span>
            <svg
              width="15"
              height="15"
              viewBox="0 0 20 20"
              fill="none"
              stroke="currentColor"
              stroke-width="1.8"
              stroke-linecap="round"
              stroke-linejoin="round"
              aria-hidden="true"
            >
              <path d="m5 8 5 5 5-5" />
            </svg>
          </button>
          <div class="rh-filter" id="rh-types" role="group" aria-label="按记录类型筛选">
            <button
              type="button"
              v-for="item in FILTERS"
              :key="item.value"
              :aria-pressed="filter === item.value"
              @click="selectFilter(item.value)"
            >
              {{ item.label }}
            </button>
          </div>
        </div>
      </header>
      <RecruitRecordDeck
        v-if="visits.length"
        v-model:single="single"
        :visits="visits"
        :filter="focus?.kind || filter"
        :events="allEvents"
      >
        <template v-if="canLoadMore && !eventsError" #earlier="{ compact }">
          <button
            v-if="compact"
            type="button"
            class="rh-link"
            :disabled="eventsLoading"
            aria-label="加载更早的记录"
            @click="loadMore"
          >
            {{ eventsLoading ? '读取中' : '更早' }}
          </button>
          <div v-else class="rh-more">
            <button class="rh-link" type="button" :disabled="eventsLoading" @click="loadMore">
              {{ eventsLoading ? '正在读取…' : '加载更早的记录' }}
            </button>
            <span class="rh-note">{{ totalText }}</span>
          </div>
        </template>
      </RecruitRecordDeck>
      <div v-else class="rh-main">
        <div v-if="timelineLoading" class="rh-skeleton" role="status" aria-label="正在读取招募记录">
          <span v-for="i in 6" :key="i" class="rc-skeleton"></span>
        </div>
        <div v-else class="rh-empty">
          <strong>{{ allEvents.length ? '没有符合条件的记录' : '暂无招募记录' }}</strong>
          <p v-if="!allEvents.length">Mower 检查公招位后，这里会显示招募进度和获得的干员。</p>
          <button
            v-else-if="!focus && filter !== 'all'"
            type="button"
            class="rh-link"
            @click="selectFilter('all')"
          >
            查看全部
          </button>
        </div>
      </div>
    </section>
    <div v-if="eventsError" class="rh-more" role="alert">
      {{ eventsError }}
      <button class="rh-link" type="button" @click="loadMore">重试</button>
    </div>
    <footer v-else-if="canLoadMore && !visits.length && !timelineLoading" class="rh-more">
      <button class="rh-link" type="button" :disabled="eventsLoading" @click="loadMore">
        {{ eventsLoading ? '正在读取…' : '加载更早的记录' }}
      </button>
    </footer>
  </div>
</template>
