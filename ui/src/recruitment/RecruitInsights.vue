<script setup>
import { computed, ref, onBeforeUnmount, onMounted, onDeactivated, watch, nextTick } from 'vue'
import ArrowBack from '@vicons/ionicons5/es/ArrowBack'
import RecruitOverview from './RecruitOverview.vue'
import RecruitTagCloud from './RecruitTagCloud.vue'
import RecruitTagRecords from './RecruitTagRecords.vue'
import RecruitTagTrend from './RecruitTagTrend.vue'
import TagArrow from './TagArrow.vue'
import TagPager from './TagPager.vue'
import { TAG_CATEGORIES, isRareTag } from './tags'
import {
  sources as sourceNames,
  tagRows,
  tagGroups,
  peers,
  tagDays,
  inkOf,
  metrics,
  pct,
  stamp,
  spark
} from './tagStatistics'
import { useTagMotion, vSelection } from './useTagMotion'
import { scrollContainerOf, smoothScrollIntoView, smoothScrollTo } from '@/utils/smoothScroll'
import './tagStatistics.css'

const props = defineProps({
  dark: Boolean,
  overview: Object,
  stats: { type: Object, default: () => ({}) },
  loading: Boolean,
  updating: Boolean,
  error: String,
  scope: String,
  tagRequest: Object,
  range: { type: String, default: '30' },
  selectedSlot: { type: [String, Number], default: 'all' },
  ranges: Array,
  options: Array
})
const emit = defineEmits(['records', 'open-calculator', 'retry', 'range', 'slot', 'back'])
const root = ref(null),
  cloud = ref(null),
  stack = ref(null),
  heading = ref(null)
defineExpose({ heading })
const { transition, arrive, motion, settle } = useTagMotion(root)
const samples = computed(() => props.stats.coverage?.complete_tag_groups ?? 0)
const rows = computed(() => tagRows(props.stats))
const groups = computed(() => tagGroups(rows.value))
const days = computed(() => tagDays(props.stats))
const scopeNote = computed(() =>
  props.stats.tag_history?.truncated || (!props.stats.tag_history && props.stats.daily?.truncated)
    ? '图表仅显示最近 ' + days.value.length + ' 天'
    : ''
)
const compared = ref(['近战位', '远程位'])
const selectedTag = ref(null)
let listScroll = 0
const visited = ref(null),
  center = ref(null)
const mode = ref('trend'),
  category = ref('all'),
  rank = ref(0)
const home = computed(() => mode.value === 'trend')
const metric = ref('daily')
const categories = [{ key: 'all', label: '全部' }, ...TAG_CATEGORIES]
const ranked = computed(() =>
  category.value === 'all'
    ? rows.value
    : rows.value.filter((row) => row.category === category.value)
)
const pageRows = computed(() => ranked.value.slice(rank.value * 8, rank.value * 8 + 8))
const selected = computed(() => rows.value.find((r) => r.tag === selectedTag.value))
const inDetail = computed(() => !!selected.value && samples.value > 0)
const current = computed(() => selected.value || rows.value[0])
const singleTag = computed(() => [current.value.tag])
const sequence = computed(() =>
  !home.value && current.value.category === category.value ? ranked.value : rows.value
)
const index = computed(() => sequence.value.indexOf(current.value))
const rankScope = computed(() =>
  sequence.value === rows.value ? '' : categories.find((c) => c.key === category.value)?.label + ' '
)
const related = computed(() => peers(props.stats.pairs, current.value.tag))
const slot = computed(() => props.stats.filters?.slot)
const menu = ref('')
const draft = ref([])
const previewTag = ref('')
const focusTag = ref('')
const highlight = computed(() => (compared.value.includes(focusTag.value) ? focusTag.value : ''))
const picker = ref(null)
const legend = ref(null)
const hidden = ref(0)
const bars = computed(() => {
  if (slot.value)
    return Object.entries(sourceNames)
      .filter(([key]) => key !== 'first_seen' || current.value.source_counts?.[key])
      .map(([key, label]) => ({ label, n: current.value.source_counts?.[key] ?? 0 }))
  return [1, 2, 3, 4].map((number) => ({
    label: number + ' 号位',
    n: current.value.slots?.find((s) => s.slot === number)?.count ?? 0
  }))
})
const maximum = computed(() => Math.max(1, ...bars.value.map((b) => b.n)))
const dropHint = computed(() =>
  current.value.drop_exposures
    ? '共对照 ' +
      current.value.drop_exposures +
      ' 次，' +
      current.value.suspected_dropped_count +
      ' 次结果不符'
    : '暂无可对照的招募结果'
)
const metricRows = computed(() => [
  ['出现次数', current.value.n, '次'],
  ['出现率', pct(current.value.n, samples.value)],
  ['选中次数', current.value.selected_count ?? 0, '次'],
  [
    '疑似掉标签',
    pct(current.value.suspected_dropped_count, current.value.drop_exposures),
    '',
    dropHint.value
  ]
])
watch(
  () => props.tagRequest,
  (req) => {
    selectedTag.value = visited.value = req?.tag || null
    mode.value = 'trend'
    menu.value = ''
    listScroll = 0
  },
  { immediate: true }
)
watch(rows, (values) => {
  compared.value = compared.value.filter((t) => values.some((r) => r.tag === t))
  if (selected.value && !home.value)
    rank.value = Math.max(0, Math.floor(ranked.value.findIndex((r) => r.tag === visited.value) / 8))
  rank.value = Math.min(rank.value, Math.max(0, Math.ceil(ranked.value.length / 8) - 1))
})
function reveal(selector, dir = 0) {
  root.value?.querySelectorAll(selector).forEach((el) => arrive(el, dir))
}
watch(
  () => props.stats,
  () =>
    reveal(
      selected.value
        ? '.figures strong,.footline b,.meterrow b,.peers,.event,.countnote'
        : '.idxBody,.countnote'
    ),
  { flush: 'post' }
)
function pickView(key) {
  if (key === mode.value) return
  mode.value = key
  focusTag.value = ''
  nextTick(() => reveal('.switchArea', home.value ? -1 : 1))
}
function changeRank(key, page, dir = 0) {
  category.value = key
  rank.value = page
  nextTick(() => reveal('.idxBody', dir))
}
async function drill(tag) {
  listScroll = root.value ? scrollContainerOf(root.value)?.scrollTop || 0 : 0
  visited.value = tag
  focusTag.value = ''
  await transition(home.value ? 'direct' : 'drill', tag, () => {
    selectedTag.value = tag
  })
  const back = root.value?.querySelector('.backArrow')
  back?.focus({ preventScroll: true })
  if (back?.getBoundingClientRect().top < 0) smoothScrollIntoView(root.value)
}
async function back() {
  await transition('list', visited.value, () => {
    selectedTag.value = null
  })
  const container = root.value && scrollContainerOf(root.value)
  if (container) smoothScrollTo(container, listScroll)
  const screen = stack.value?.querySelector('.screen')
  const field = screen?.querySelector('.cloudField')
  if (field) field.restoring = true
  const target = screen?.querySelector('.visited')
  const origin =
    target && target.style.pointerEvents !== 'none'
      ? target
      : screen?.querySelector('.picktrigger,.navChoice button')
  origin?.focus({ preventScroll: true })
  if (field) field.restoring = false
}
async function switchTag(tag) {
  if (!tag || selectedTag.value === tag) return
  const dir = Math.sign(
    rows.value.findIndex((r) => r.tag === tag) - rows.value.indexOf(current.value)
  )
  settle()
  selectedTag.value = tag
  await nextTick()
  reveal(
    '.currentTag,.rankPosition,.figures strong,.footline b,.meterrow b,.peers,.event,.emptymsg,.navnote .source,.countnote',
    dir
  )
  if (stack.value && document.activeElement === document.body)
    root.value?.querySelector('.picktrigger')?.focus({ preventScroll: true })
}
function neighbor(dir) {
  switchTag(sequence.value[index.value + dir]?.tag)
}
function openPicker() {
  settle()
  previewTag.value = ''
  draft.value = compared.value.slice()
  menu.value = 'chooser'
}
watch(
  picker,
  (panel, _, cleanup) => {
    if (!panel) return
    const node = panel.querySelector('button[aria-pressed=true]') || panel.querySelector('button')
    node?.focus({ preventScroll: true })
    if (!selected.value) {
      if (node && node.getBoundingClientRect().top < 0) smoothScrollIntoView(panel)
      return
    }
    const container = scrollContainerOf(panel)
    const fit = () => {
      const bottom =
        container === document.scrollingElement
          ? window.innerHeight
          : container.getBoundingClientRect().bottom
      const space = bottom - stack.value.getBoundingClientRect().top
      panel.style.setProperty('--picker-space', space + 'px')
    }
    fit()
    const list = panel.querySelector('.pickerGroups')
    if (node && list.scrollHeight > list.clientHeight)
      smoothScrollIntoView(node, { block: 'nearest' })
    if (typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(fit)
    observer.observe(container)
    observer.observe(stack.value)
    cleanup(() => observer.disconnect())
  },
  { flush: 'post' }
)
function selectSlot(value) {
  dismiss()
  emit('slot', value)
}
function dismiss() {
  if (!menu.value) return
  const multi = menu.value === 'chooser'
  if (multi && !selected.value) {
    compared.value = draft.value
    if (previewTag.value) cloud.value?.select(previewTag.value)
  }
  menu.value = ''
  nextTick(() =>
    root.value?.querySelector(multi ? '.picktrigger' : '.selector')?.focus({ preventScroll: true })
  )
}
function toggle(tag) {
  if (selected.value) {
    dismiss()
    switchTag(tag)
    return
  }
  previewTag.value = tag
  draft.value = draft.value.includes(tag)
    ? draft.value.filter((t) => t !== tag)
    : [...draft.value, tag]
}
function remove(tag) {
  focusTag.value = ''
  cloud.value?.preview('')
  compared.value = compared.value.filter((t) => t !== tag)
}
function legendFocus(tag) {
  focusTag.value = tag
  cloud.value?.preview(tag)
}
function keydown(e) {
  if (e.ctrlKey || e.altKey || e.metaKey) return
  if (e.key === 'Escape') {
    if (menu.value) dismiss()
    else if (selected.value) back()
    else return
  } else if (selected.value && !menu.value && ['ArrowLeft', 'ArrowRight'].includes(e.key))
    neighbor(e.key === 'ArrowLeft' ? -1 : 1)
  else if (e.key === 'Tab' && picker.value) {
    const controls = picker.value.querySelectorAll('button:not(:disabled)')
    const first = controls[0],
      last = controls[controls.length - 1]
    if (e.shiftKey && e.target === first) last.focus()
    else if (!e.shiftKey && e.target === last) first.focus()
    else return
  } else return
  e.preventDefault()
}
function fitLegend() {
  const box = legend.value
  if (!box || !box.clientWidth) return
  const items = [...box.querySelectorAll('.seriesLabel')]
  const gap = parseFloat(getComputedStyle(box).columnGap) || 0
  items.forEach((item) => (item.hidden = false))
  const widths = items.map((item) => item.offsetWidth)
  let space = widths.reduce((a, b) => a + b + gap, -gap),
    n = 0
  if (space > box.clientWidth)
    while (space + gap + 60 > box.clientWidth && n < items.length) space -= widths[n++] + gap
  items.forEach((item, i) => (item.hidden = i < n))
  hidden.value = n
}
watch(
  [legend, compared, metric],
  ([node], [old, previous], cleanup) => {
    if (!node || typeof ResizeObserver === 'undefined') return
    fitLegend()
    const observer = new ResizeObserver(fitLegend)
    observer.observe(node)
    cleanup(() => observer.disconnect())
    if (old === node)
      node.querySelectorAll('.seriesLabel').forEach((el) => {
        if (!previous.includes(el.dataset.ink)) arrive(el, 0, 0.06)
      })
  },
  { flush: 'post' }
)
function outside(e) {
  if (menu.value === 'slot' && !root.value?.querySelector('.anchor')?.contains(e.target))
    menu.value = ''
}
onMounted(() => document.addEventListener('pointerdown', outside))
onBeforeUnmount(() => document.removeEventListener('pointerdown', outside))
onDeactivated(() => {
  menu.value = ''
  settle()
})
function fade(el, done) {
  el.inert = true
  const animation = motion(
    el,
    [
      { opacity: 1, transform: 'translateY(0)' },
      { opacity: 0, transform: el.matches('section') ? 'translateY(-6px)' : 'none' }
    ],
    0.39
  )
  if (animation) animation.finished.then(done, done)
  else done()
}
</script>

<template>
  <section
    ref="root"
    class="rc-insights"
    :class="{ 'is-dark': dark }"
    aria-label="标签统计"
    @keydown="keydown"
  >
    <div class="sheet">
      <header class="head" :class="{ hasTag: inDetail }" :inert="menu === 'chooser'">
        <nav class="crumb" aria-label="面包屑">
          <button
            type="button"
            class="backArrow"
            :aria-label="inDetail ? '返回标签统计' : '返回公招统计'"
            @click="inDetail ? back() : emit('back')"
          >
            <ArrowBack width="21" height="21" aria-hidden="true" />
          </button>
          <button type="button" class="crumbRoot" @click="emit('back')">公招统计</button>
          <span class="crumbRoot" aria-hidden="true">/</span>
          <template v-if="inDetail">
            <button type="button" class="crumbParent" @click="back">标签统计</button>
            <span class="crumbParent" aria-hidden="true">/</span>
            <h1 ref="heading" tabindex="-1" aria-current="page">
              <button
                type="button"
                class="picktrigger"
                aria-haspopup="dialog"
                :aria-expanded="menu === 'chooser'"
                :aria-label="current.tag + '，切换标签'"
                @click="openPicker"
              >
                <span class="currentTag" :class="{ gold: isRareTag(current.tag) }">{{
                  current.tag
                }}</span>
                <TagArrow />
              </button>
            </h1>
          </template>
          <h1 v-else ref="heading" tabindex="-1" aria-current="page">标签统计</h1>
        </nav>
        <div v-if="inDetail" class="switcher" role="group" aria-label="切换标签">
          <button type="button" :disabled="!index" aria-label="上一个标签" @click="neighbor(-1)">
            <TagArrow :angle="90" />
          </button>
          <span class="rankPosition" aria-live="polite" aria-atomic="true">
            <span class="visually-hidden">{{ current.tag }}</span>{{ rankScope }}第
            {{ index + 1 }} 名
          </span>
          <button
            type="button"
            :disabled="index === sequence.length - 1"
            aria-label="下一个标签"
            @click="neighbor(1)"
          >
            <TagArrow :angle="-90" />
          </button>
        </div>
        <span v-if="updating" class="muted updating" role="status" :data-tip="scope">正在更新</span>
        <div class="tools">
          <div v-selection class="seg" role="group" aria-label="统计时段">
            <button
              v-for="item in ranges"
              :key="item.value"
              type="button"
              :aria-pressed="range === item.value"
              :aria-label="item.label"
              @click="emit('range', item.value)"
            >
              <template v-if="item.value !== 'all'"
                ><span class="near">近 </span>{{ item.value }} 天</template
              ><template v-else>全部</template>
            </button>
          </div>
          <div class="anchor">
            <button
              type="button"
              class="selector"
              :aria-expanded="menu === 'slot'"
              @click="menu = menu === 'slot' ? '' : 'slot'"
            >
              {{ options?.find((o) => o.value === selectedSlot)?.label || '全部公招位'
              }}<TagArrow />
            </button>
            <div v-if="menu === 'slot'" class="menu">
              <button
                type="button"
                v-for="item in options"
                :key="item.value"
                :aria-pressed="item.value === selectedSlot"
                @click="selectSlot(item.value)"
              >
                {{ item.label }}<b v-if="item.value === selectedSlot">✓</b>
              </button>
            </div>
          </div>
        </div>
      </header>
      <div ref="stack" class="stack">
        <div v-if="error" role="alert" class="rc-error-strip">
          {{ error }}<span v-if="samples">仍显示上次读取的数据（{{ scope }}）</span>
          <button class="link" type="button" @click="emit('retry')">重新读取</button>
        </div>
        <div
          v-if="!samples && loading"
          class="panel rc-skeleton"
          role="status"
          aria-label="正在读取标签统计"
        ></div>
        <div v-else-if="!samples && !error" class="panel emptymsg" role="status">
          所选范围内暂无完整的标签组
        </div>
        <div
          v-else-if="samples && !selected"
          key="hub"
          class="screen hub panel"
          :inert="menu === 'chooser'"
        >
          <header class="cloudHead">
            <div class="cloudHeading">
              <h2>标签分布</h2>
              <span
                class="countnote"
                data-tip="每个公招位的 5 个标签全部识别后计 1 次。重复查看只计一次，确认刷新后另计。"
                >完整识别 {{ samples }} 次</span
              >
            </div>
            <div v-selection class="seg navChoice" role="group" aria-label="标签统计视图">
              <button type="button" :aria-pressed="home" @click="pickView('trend')">
                趋势对比
              </button>
              <button type="button" :aria-pressed="!home" @click="pickView('rank')">
                标签排行
              </button>
            </div>
          </header>
          <div class="switchArea" :data-mode="mode">
            <template v-if="home">
              <RecruitTagCloud
                ref="cloud"
                :rows="rows"
                :total="samples"
                :compared="compared"
                :center="center"
                :visited="visited"
                :initial="visited"
                @center="center = $event"
                @open="drill"
                @highlight="focusTag = $event"
              />
              <div class="chartControls">
                <div class="legendTools">
                  <button
                    type="button"
                    class="picktrigger comparePicker"
                    aria-haspopup="dialog"
                    :aria-expanded="menu === 'chooser'"
                    :aria-label="'选择对比标签，已选 ' + compared.length + ' 个'"
                    @click="openPicker"
                  >
                    对比标签 <b v-if="compared.length">{{ compared.length }}</b><TagArrow />
                  </button>
                  <div class="legendKeys" ref="legend" aria-live="polite">
                    <button
                      v-if="compared.length === rows.length"
                      type="button"
                      class="quickClear"
                      @click="compared = []"
                    >
                      清空
                    </button>
                    <template v-else>
                      <button
                        v-for="tag in compared"
                        :key="tag"
                        type="button"
                        class="seriesLabel"
                        :class="{ faint: highlight && highlight !== tag }"
                        :data-ink="tag"
                        :style="{ '--tone': inkOf(tag) }"
                        :aria-label="'从对比中移除' + tag"
                        @pointerenter="$event.pointerType !== 'touch' && legendFocus(tag)"
                        @focus="$event.target.matches(':focus-visible') && legendFocus(tag)"
                        @pointerleave="legendFocus('')"
                        @blur="legendFocus('')"
                        @click="remove(tag)"
                      >
                        <i /><span class="itemName">{{ tag }}</span
                        ><span class="cross" aria-hidden="true">×</span>
                      </button>
                      <button
                        v-if="hidden"
                        type="button"
                        class="moreTags"
                        aria-haspopup="dialog"
                        @click="openPicker"
                      >
                        另 {{ hidden }} 个
                      </button>
                    </template>
                  </div>
                </div>
                <div v-selection class="seg scales" role="group" aria-label="趋势指标">
                  <button
                    v-for="(name, key) in metrics"
                    :key="key"
                    type="button"
                    :aria-pressed="metric === key"
                    @click="metric = key"
                  >
                    {{ name }}
                  </button>
                </div>
              </div>
              <RecruitTagTrend
                :tags="compared"
                :days="days"
                :metric="metric"
                :highlight="highlight"
                @highlight="focusTag = $event"
              />
            </template>
            <section v-else class="catalogue">
              <div class="chartHead">
                <div v-selection class="seg" role="group" aria-label="排行分类">
                  <button
                    v-for="cat in categories"
                    :key="cat.key"
                    type="button"
                    :aria-pressed="category === cat.key"
                    @click="changeRank(cat.key, 0)"
                  >
                    {{ cat.label }}
                  </button>
                </div>
              </div>
              <div class="indexgrid idxHead">
                <span>标签</span><span>出现次数</span><span>出现率</span><span>选中次数</span
                ><span class="sparkname">近 {{ Math.min(30, days.length) }} 天趋势</span
                ><span>上次出现</span>
              </div>
              <div class="idxBody">
                <button
                  v-for="row in pageRows"
                  :key="row.tag"
                  type="button"
                  class="indexgrid"
                  :class="{ visited: visited === row.tag }"
                  :data-tag="row.tag"
                  @click="drill(row.tag)"
                >
                  <span class="itemName" :class="{ gold: isRareTag(row.tag) }">{{ row.tag }}</span>
                  <span class="itemN">{{ row.n }}<span class="mobileStat"> 次</span></span>
                  <span class="itemRate">{{ pct(row.n, samples) }}</span><span class="pickedN">{{
                    row.selected_count ?? 0
                  }}</span>
                  <span
                    class="spark"
                    aria-hidden="true"
                    :style="{ color: row.n ? inkOf(row.tag) : 'var(--edge)' }"
                    ><svg v-if="days.length" viewBox="0 0 140 32" preserveAspectRatio="none">
                      <path
                        :d="spark(days, row.tag) + 'L140 32L0 32Z'"
                        fill="currentColor"
                        opacity=".09"
                      />
                      <path
                        :d="spark(days, row.tag)"
                        vector-effect="non-scaling-stroke"
                        stroke-linecap="round"
                        fill="none"
                        stroke="currentColor"
                        stroke-width="1.65"
                      /></svg
                  ></span>
                  <span class="meta">{{ stamp(row.last_seen_at).join(' ') }}</span>
                </button>
              </div>
              <div class="row listfooter">
                <span class="muted">共 {{ ranked.length }} 个标签</span
                ><TagPager
                  :page="rank"
                  :count="ranked.length"
                  :size="8"
                  @turn="changeRank(category, rank + $event, $event)"
                />
              </div>
            </section>
          </div>
        </div>
        <div
          v-else-if="samples"
          key="detail"
          class="screen detail"
          :style="{ '--curve': inkOf(current.tag) }"
          :inert="menu === 'chooser'"
        >
          <div class="dual">
            <article class="panel chartbox">
              <div class="row graphhead">
                <div class="pair">
                  <h2>出现趋势</h2>
                  <span
                    class="countnote"
                    data-tip="每个公招位的 5 个标签全部识别后计 1 次。重复查看只计一次，确认刷新后另计。"
                    >完整识别 {{ samples }} 次</span
                  >
                </div>
                <div class="detailLegend"><span>出现次数</span><span>出现率</span></div>
              </div>
              <div class="figures" aria-live="polite">
                <div
                  v-for="([label, value, unit, hint], i) in metricRows"
                  :key="label"
                  :data-tip="hint"
                >
                  <span class="muted">{{ label }}</span><strong :class="{ lead: !i }"
                    >{{ value }}<span class="unit" v-if="unit">{{ unit }}</span></strong
                  >
                </div>
              </div>
              <div class="trend">
                <RecruitTagTrend detail :tags="singleTag" :days="days" metric="rate" />
              </div>
              <div class="footline">
                <span v-if="current.last_seen_at != null"
                  >{{ current.groups_since_last ? '上次出现' : '最近一次出现' }}
                  <b>{{ stamp(current.last_seen_at).join(' ') }}</b></span
                >
                <span v-else>所选时段内未出现</span>
                <span v-if="current.groups_since_last"
                  >此后连续 <b>{{ current.groups_since_last }}</b> 次未出现</span
                >
              </div>
            </article>
            <aside class="panel side">
              <div class="row">
                <h2>{{ slot ? slot + ' 号位标签来源' : '公招位分布' }}</h2>
                <span class="muted">出现次数</span>
              </div>
              <div class="slotrows" :class="{ three: bars.length === 3 }">
                <div v-for="bar in bars" :key="bar.label" class="meterrow">
                  <span class="slabel">{{ bar.label }}</span><span class="track"
                    ><i :style="{ width: (100 * bar.n) / maximum + '%' }" /></span
                  ><b>{{ bar.n }}<small> 次</small></b>
                </div>
              </div>
              <div class="related">
                <div class="row"><h2>同时出现的标签</h2></div>
                <div class="peers">
                  <span v-for="row in related" :key="row.tag" :class="{ gold: isRareTag(row.tag) }"
                    >{{ row.tag }}<b>{{ row.n }} 次</b></span
                  >
                  <span v-if="!related.length">暂无其他标签</span>
                </div>
              </div>
            </aside>
          </div>
          <RecruitTagRecords
            :row="current"
            :stats="stats"
            @open-calculator="emit('open-calculator', $event)"
            @records="emit('records', $event)"
          />
        </div>
        <Transition :css="false" @leave="fade"
          ><div v-if="menu === 'chooser'" class="obscure" @click="dismiss"
        /></Transition>
        <Transition :css="false" @leave="fade">
          <section
            v-if="menu === 'chooser'"
            ref="picker"
            class="picker dataPicker"
            :class="{ multiChooser: !selected }"
            role="dialog"
            aria-modal="true"
            :aria-label="selected ? '切换标签' : '对比标签'"
          >
            <div v-if="selected" class="row">
              <h2>切换标签</h2>
              <button type="button" class="step" aria-label="关闭标签选择" @click="dismiss">
                ×
              </button>
            </div>
            <div v-else class="row">
              <div class="pickerCaption">
                <h2>对比标签</h2>
                <span class="optionTotal" aria-live="polite"
                  >{{ draft.length }} / {{ rows.length }}</span
                >
              </div>
              <div class="pickerActions">
                <button
                  type="button"
                  class="link"
                  :disabled="draft.length === rows.length"
                  @click="draft = rows.map((r) => r.tag)"
                >
                  全选</button
                ><button type="button" class="link" :disabled="!draft.length" @click="draft = []">
                  清空</button
                ><button type="button" class="finish" @click="dismiss">完成</button>
              </div>
            </div>
            <div class="pickerGroups">
              <section v-for="group in groups" :key="group.key" class="optGroup">
                <h3>{{ group.label }}</h3>
                <div class="choiceGrid">
                  <button
                    v-for="row in group.items"
                    :key="row.tag"
                    type="button"
                    class="choiceItem"
                    :style="{ '--tone': inkOf(row.tag) }"
                    :aria-pressed="selected ? selected.tag === row.tag : draft.includes(row.tag)"
                    :aria-label="row.tag + '，出现 ' + row.n + ' 次'"
                    @click="toggle(row.tag)"
                  >
                    <span class="marked" aria-hidden="true"
                      ><svg width="13" height="13" viewBox="0 0 16 16" aria-hidden="true">
                        <path
                          d="M2.4 8 6.4 12 13.5 4"
                          fill="none"
                          stroke="currentColor"
                          stroke-linecap="round"
                          stroke-linejoin="round"
                          stroke-width="2.2"
                        /></svg
                    ></span>
                    <span class="optionName">{{ row.tag }}</span><span class="tally">{{
                      row.n
                    }}</span>
                  </button>
                </div>
              </section>
            </div>
          </section>
        </Transition>
      </div>
      <RecruitOverview
        v-if="samples && selected?.tag === '支援机械'"
        robots-only
        :overview="overview"
        :stats="stats"
      />
      <p v-if="scopeNote" class="muted">{{ scopeNote }}</p>
    </div>
  </section>
</template>
