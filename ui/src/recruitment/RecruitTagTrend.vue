<script setup>
import { computed, ref, onMounted, onBeforeUnmount, watch, nextTick } from 'vue'
import { readings, metrics, inkOf, clamp, dateLabel, pct } from './tagStatistics'
import { axesFor, columns, tracePath, glide } from './tagPlot'
import { reduced } from './useTagMotion'

const props = defineProps({
  days: Array,
  tags: Array,
  metric: String,
  detail: Boolean,
  highlight: String
})
const emit = defineEmits(['highlight'])
const root = ref(null)
const width = ref(0),
  height = ref(0)

const tip = ref(null)
const info = ref(null)
const series = computed(() => readings(props.days, props.tags, props.metric))

const chart = computed(() => {
  if (!series.value.length || !props.days.length || width.value < 100 || height.value < 50)
    return null
  const scale = axesFor(
    width.value,
    height.value,
    props.metric,
    series.value,
    props.days,
    props.detail
  )
  const bars = props.detail ? columns(series.value[0].raw, scale) : []
  const markers = scale.dx >= (props.detail ? 16 : 32) && series.value.length <= 4
  return {
    ...scale,
    bars,
    lines: series.value.map(({ tag, points }) => ({
      tag,
      markers: markers
        ? points.flatMap((n, j) => (n == null ? [] : [{ x: scale.x(j), y: scale.y(n) }]))
        : [],
      ...tracePath(points, scale)
    }))
  }
})
let observer
function size() {
  width.value = root.value.clientWidth
  height.value = root.value.clientHeight
}
function outside(event) {
  if (!root.value.contains(event.target)) reset()
}
onMounted(() => {
  size()
  observer = new ResizeObserver(size)
  observer.observe(root.value)
  document.addEventListener('pointerdown', outside)
})
onBeforeUnmount(() => {
  observer?.disconnect()
  document.removeEventListener('pointerdown', outside)
  cancelAnimationFrame(root.value.tween)
})
function reset() {
  if (!info.value) return
  info.value = null
  emit('highlight', '')
}
watch(chart, async (next, old) => {
  reset()
  const node = root.value
  if (!node || !old) return
  cancelAnimationFrame(node.tween)
  node.querySelectorAll('.departing').forEach((el) => el.remove())
  if (
    !next ||
    reduced() ||
    next.base !== old.base ||
    next.right + next.inset !== old.right + old.inset
  )
    return
  const lines = () => [...node.querySelectorAll('g.series,g.graphLine,g.dailyBars')]
  const before = lines().map((el) => el.cloneNode(true))
  await nextTick()
  if (node !== root.value || next !== chart.value) return
  // 长时间范围或大量标签用交叉淡入淡出，避免在每帧重写数千个坐标。
  glide(node, before, lines(), props.days.length * props.tags.length <= 1000)
  if (next.horizontal.at(-1)?.label !== old.horizontal.at(-1)?.label || next.last !== old.last)
    node.querySelector('.plotAxes')?.animate([{ opacity: 0.2 }, { opacity: 1 }], { duration: 294 })
})
const total = computed(() => props.metric === 'total')
function move(e) {
  const c = chart.value
  if (!c) return
  const rect = root.value.getBoundingClientRect()
  const i = clamp(
    Math.round((((e.clientX - rect.left) * width.value) / rect.width - c.left) / c.dx),
    0,
    c.last
  )
  const date = props.days[i]
  const values = series.value.map((row) => ({ tag: row.tag, n: row.points[i], raw: row.raw[i] }))
  const dist = (row) => (row.n == null ? Infinity : Math.abs(c.y(row.n) - (e.clientY - rect.top)))
  const ordered = values.slice().sort((a, b) => dist(a) - dist(b))
  const shown = values.length > 5 ? ordered.slice(0, 5) : values
  if (!props.detail)
    emit('highlight', dist(ordered[0]) < 16 || values.length > 5 ? ordered[0].tag : '')
  const x = c.x(i)
  info.value = { x, date, shown, i }
  nextTick(() => {
    if (!tip.value) return
    const w = tip.value.offsetWidth,
      offset = props.detail ? 11 : 14
    tip.value.style.left =
      clamp(
        x + offset + w > width.value ? x - w - offset : x + offset,
        0,
        Math.max(0, width.value - w)
      ) + 'px'
    if (!props.detail)
      tip.value.style.top = Math.max(0, (height.value - tip.value.offsetHeight) / 2 - 8) + 'px'
  })
}
function display(row) {
  if (row.n == null) return '—'
  return props.metric === 'rate' ? pct(row.raw, info.value.date.tag_groups) : row.n + ' 次'
}
</script>
<template>
  <div
    ref="root"
    :class="[detail ? 'graphic' : 'multi', { dense: tags.length > 5 }]"
    role="img"
    :aria-label="
      (detail ? '每日出现次数（左轴）和出现率（右轴）' : metrics[metric]) + '，' + tags.join('、')
    "
    @pointermove="move"
    @pointerdown="move"
    @pointerleave="$event.pointerType !== 'touch' && reset()"
    @pointercancel="reset"
  >
    <div v-if="!tags.length || !days.length" class="compareEmpty">
      {{ tags.length ? '暂无每日记录' : '从「对比标签」中选择要看的趋势' }}
    </div>
    <svg v-else-if="chart" :viewBox="'0 0 ' + width + ' ' + height" aria-hidden="true">
      <g class="plotAxes">
        <template v-for="({ py, label }, i) in chart.horizontal" :key="label">
          <line
            :x1="chart.left - chart.inset"
            :x2="chart.right + chart.inset"
            :y1="py"
            :y2="py"
            stroke="var(--edge)"
            :opacity="i ? 0.77 : 1"
          />
          <text :x="chart.left - chart.inset - 7" :y="py + 4" text-anchor="end">{{ label }}</text>
        </template>
        <text
          v-for="tick in chart.percentages"
          :key="tick.label"
          :x="chart.right + chart.inset + 6"
          :y="tick.py + 4"
        >
          {{ tick.label }}
        </text>
        <text
          v-for="tick in chart.vertical"
          :key="tick.x"
          :x="tick.x"
          :y="height - 5"
          text-anchor="middle"
        >
          {{ tick.label }}
        </text>
      </g>
      <g class="curves" fill="none" stroke-linejoin="round" stroke-linecap="round">
        <g v-if="detail" class="dailyBars" fill="var(--bar)" :data-ink="'count-' + tags[0]">
          <rect
            v-for="bar in chart.bars"
            :key="bar.x"
            :x="bar.x"
            :y="bar.y"
            :width="bar.width"
            :height="bar.h"
            :rx="bar.rx"
            :class="{ lit: info && Math.abs(info.x - bar.x - bar.width / 2) < 1 }"
          />
        </g>
        <g
          v-for="line in chart.lines"
          :key="line.tag"
          :class="
            detail
              ? 'graphLine'
              : [
                  'series',
                  { strong: highlight === line.tag, faint: highlight && highlight !== line.tag }
                ]
          "
          :data-ink="line.tag"
          :style="{ color: inkOf(line.tag) }"
        >
          <path
            v-if="!detail && tags.length === 1"
            opacity=".06"
            :d="line.area"
            fill="currentColor"
          />
          <path
            :d="line.d"
            :class="{ trace: !detail }"
            :stroke-width="chart.dx < 7 ? 1.85 : 2.5"
            stroke="currentColor"
          />
          <circle
            v-for="pt in line.markers"
            :key="'pt' + pt.x"
            :cx="pt.x"
            :cy="pt.y"
            :r="chart.dx > 44 ? 3.3 : 2.6"
            fill="currentColor"
            stroke="var(--face)"
            stroke-width="1.2"
          />
          <circle
            v-for="dot in line.markers.length ? [] : line.dots"
            :key="dot.x"
            :cx="dot.x"
            :cy="dot.y"
            r="2.6"
            fill="currentColor"
          />
        </g>
      </g>
      <g v-if="info" class="probe following" :style="{ transform: 'translateX(' + info.x + 'px)' }">
        <path
          :d="'M0 ' + chart.top + 'V' + chart.base"
          stroke="var(--sub)"
          opacity=".55"
          stroke-dasharray="4 4"
          fill="none"
        />
        <template v-for="row in info.shown" :key="row.tag">
          <circle
            v-if="row.n != null"
            cx="0"
            :cy="chart.y(row.n)"
            r="4"
            :fill="inkOf(row.tag)"
            stroke="var(--face)"
            stroke-width="1.8"
          />
        </template>
      </g>
    </svg>
    <div v-if="info && detail" ref="tip" class="g-tip">
      {{ dateLabel(info.date.date) }}
      <template v-if="info.date.tag_groups">
        完整识别 {{ info.date.tag_groups }} 次<br />
        <strong>出现 {{ info.shown[0].raw }} 次 &nbsp;{{ display(info.shown[0]) }}</strong>
      </template>
      <strong v-else>当天无记录</strong>
    </div>
    <div v-else-if="info" ref="tip" class="curveInfo">
      {{ total ? '截至 ' : '' }}{{ dateLabel(info.date.date)
      }}{{
        total
          ? ''
          : info.date.tag_groups
            ? ' 完整识别 ' + info.date.tag_groups + ' 次'
            : ' 当天无记录'
      }}
      <div v-for="row in info.shown" :key="row.tag">
        <span><i :style="{ '--tone': inkOf(row.tag) }" />{{ row.tag }}</span>
        <b>{{ display(row) }}</b>
      </div>
      <small v-if="tags.length > info.shown.length"
        >另有 {{ tags.length - info.shown.length }} 个标签</small
      >
    </div>
  </div>
</template>
