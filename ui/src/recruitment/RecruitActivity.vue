<script setup>
import { computed, ref, watch } from 'vue'
import { use, format } from 'echarts/core'
import { LineChart } from 'echarts/charts'
import { CanvasRenderer } from 'echarts/renderers'
import {
  GridComponent,
  TooltipComponent,
  DataZoomComponent,
  MarkPointComponent
} from 'echarts/components'
import VChart from 'vue-echarts'
import { historyChartOption } from '@/utils/historyChart'
import { ACTIVITY_METRICS, selectedDay, dayReadout } from './activity'
import { countText } from './format'

use([
  GridComponent,
  TooltipComponent,
  DataZoomComponent,
  MarkPointComponent,
  LineChart,
  CanvasRenderer
])

const props = defineProps({
  stats: { type: Object, required: true },
  date: { type: String, default: null },
  topic: { type: String, default: 'results' },
  dark: Boolean,
  busy: Boolean
})
const emit = defineEmits(['update:date', 'update:topic'])
const metric = computed(
  () => ACTIVITY_METRICS.find((item) => item.topic === props.topic) || ACTIVITY_METRICS[0]
)
const days = computed(() => props.stats.daily?.days || [])
const selected = computed(() => selectedDay(days.value, props.date))
const measured = computed(
  () =>
    (props.stats.guarantees?.known_groups || props.stats.summary?.known_guarantee_groups || 0) > 0
)
const chart = ref(null)
const option = computed(() => {
  const rows = days.value
  const { key, label, unit } = metric.value
  const color = props.dark ? '#63e2b7' : '#149365'
  const config = historyChartOption({
    name: label,
    color,
    isDark: props.dark,
    xData: rows.map((day) => day.date),
    yData: rows.map((day) => (Number.isFinite(day[key]) ? day[key] : null)),
    valueFormatter: countText,
    tooltipFormatter([point]) {
      const day = rows[point?.dataIndex]
      if (!day) return ''
      const extra = day.top ? `<br/>高级资深干员 <b>${countText(day.top)} 组</b>` : ''
      return `<span style="font-size:11px;opacity:.75">${format.encodeHTML(day.date)}</span><br/><b>${label}</b> <b style="font-size:14px;color:${color}">${countText(day[key])} ${unit}</b>${extra}`
    }
  })
  config.animation = !globalThis.matchMedia?.('(prefers-reduced-motion: reduce)').matches
  config.backgroundColor = 'transparent'
  config.grid.bottom = 12
  config.tooltip.confine = true
  config.yAxis.min = 0
  config.yAxis.minInterval = 1
  config.yAxis.splitNumber = 4
  config.xAxis.axisLabel.hideOverlap = true
  // 随指标更新保留缩放范围，日期切换只移动选中的采样点。
  config.dataZoom = [
    { type: 'inside', minValueSpan: Math.min(2, rows.length - 1), preventDefaultMouseMove: false }
  ]
  const day = selected.value
  const data = Number.isFinite(day?.[key]) ? [{ coord: [day.date, day[key]] }] : []
  config.series[0].markPoint = {
    silent: true,
    animation: false,
    symbol: 'circle',
    symbolSize: 9,
    label: { show: false },
    itemStyle: { color, borderWidth: 2, borderColor: props.dark ? '#202628' : '#fff' },
    data
  }
  return config
})

const totals = computed(() =>
  ACTIVITY_METRICS.map((item) => ({
    ...item,
    value: countText(
      item.key === 'four_plus_groups' && !measured.value ? null : props.stats.summary?.[item.key]
    )
  }))
)

// 图表跨整页宽度，普通滚轮留给页面滚动。
function routeWheel(event) {
  if (!event.ctrlKey) event.stopPropagation()
}

function pickDate({ offsetX, offsetY }) {
  const view = chart.value?.chart
  if (!view?.containPixel({ gridIndex: 0 }, [offsetX, offsetY])) return
  const index = view.convertFromPixel({ xAxisIndex: 0 }, offsetX)
  const day = days.value[index]
  if (day) emit('update:date', day.date)
}

function showDate(index) {
  chart.value?.chart?.dispatchAction({ type: 'showTip', seriesIndex: 0, dataIndex: index })
}
function hideDate() {
  chart.value?.chart?.dispatchAction({ type: 'hideTip' })
}

// 日期导航越过缩放窗口时，平移横轴，让选中的日期留在图内。
watch(
  selected,
  (day) => {
    if (!day || !chart.value?.chart) return
    const zoom = chart.value.chart.getOption()?.dataZoom?.[0]
    const index = days.value.indexOf(day)
    if (!zoom || (index >= zoom.startValue && index <= zoom.endValue)) return
    const span = zoom.endValue - zoom.startValue
    const startValue = Math.max(
      0,
      Math.min(index - Math.floor(span / 2), days.value.length - 1 - span)
    )
    chart.value.chart.dispatchAction({ type: 'dataZoom', startValue, endValue: startValue + span })
  },
  { flush: 'post' }
)

function step(event, index, direction) {
  const day = days.value[index + direction]
  if (!day) return
  emit('update:date', day.date)
  const button = event.currentTarget
  const next = direction < 0 ? button.previousElementSibling : button.nextElementSibling
  next?.focus()
}
</script>

<template>
  <div class="activity">
    <div
      class="metrics"
      :class="{ 'has-long': totals.some((item) => item.value.length >= 5) }"
      role="group"
      aria-label="选择统计内容和招募趋势"
    >
      <button
        v-for="item in totals"
        :key="item.key"
        type="button"
        class="metric"
        :aria-pressed="metric.key === item.key"
        :data-tip="item.hint"
        @click="emit('update:topic', item.topic)"
      >
        <span class="metric__label">{{ item.label }}</span>
        <span class="metric__value">
          <strong v-if="busy" class="rc-skeleton" aria-hidden="true">&nbsp;</strong>
          <strong v-else>{{ item.value }}</strong>
          <small>{{ item.unit }}</small>
        </span>
      </button>
    </div>
    <div v-if="busy" class="plot" role="status" aria-label="正在加载招募趋势">
      <div class="plot__chart rc-skeleton" />
    </div>
    <p v-else-if="!days.length" class="rc-empty">所选范围内暂无招募记录。</p>
    <div v-else-if="metric.key === 'four_plus_groups' && !measured" class="rc-empty">
      <strong>暂无保底星级记录</strong>
      <p>Mower 识别出一组中的全部 5 个标签后，会计算各个组合的保底星级。</p>
    </div>
    <div
      v-else
      class="plot"
      role="group"
      @wheel.capture.passive="routeWheel"
      aria-description="按住 Ctrl 滚动滚轮，或用双指缩放曲线"
      :aria-label="metric.label + '，可用左右方向键切换日期'"
    >
      <v-chart
        ref="chart"
        class="plot__chart"
        :key="days[0].date + days.at(-1).date"
        :option="option"
        :theme="dark ? 'dark' : undefined"
        autoresize
        aria-hidden="true"
        @zr:click="pickDate"
      />
      <div class="rc-sr">
        <button
          v-for="(day, index) in days"
          :key="day.date"
          type="button"
          class="plot__day"
          :aria-pressed="day === selected"
          :aria-label="dayReadout(day) + '，查看当日明细'"
          :tabindex="day === selected ? 0 : -1"
          @focus="showDate(index)"
          @blur="hideDate"
          @keydown.esc="hideDate"
          @keydown.left.prevent="step($event, index, -1)"
          @keydown.right.prevent="step($event, index, 1)"
          @click="emit('update:date', day.date)"
        >
          {{ day.date }}
        </button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.activity {
  display: flex;
  flex-direction: column;
  container: activity / inline-size;
  min-width: 0;
  align-self: stretch;
  width: 100%;
}

.metrics {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 12px;
  margin: 0 var(--rc-panel-pad);
}
.metric {
  position: relative;
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  align-content: center;
  gap: 2px 8px;
  padding: 10px 6px 14px;
  border: none;
  font: inherit;
  line-height: 1.2;
  color: var(--rc-muted);
  cursor: pointer;
  background: transparent;
  text-align: left;
  transition: color 160ms var(--rc-ease);
}
.metric__label {
  font-size: 14px;
  font-weight: 550;
}
.metric__value {
  display: inline-flex;
  align-items: baseline;
  gap: 4px;
}
.metric__value strong {
  display: inline-block;
  font-size: clamp(22px, 3.2cqi, 34px);
  line-height: clamp(27px, 3.84cqi, 41px);
  color: var(--rc-ink);
  letter-spacing: -0.04em;
  font-weight: 650;
  transition: color 160ms var(--rc-ease);
}
.metrics.has-long strong {
  font-size: clamp(18px, 2.6cqi, 28px);
}
.metric::after {
  position: absolute;
  left: 0;
  bottom: 0;
  width: 100%;
  height: 3px;
  background: var(--rc-accent);
  content: '';
  transform-origin: left;
  transform: scaleX(0);
  transition: transform 230ms var(--rc-ease);
}
.metric:hover::after {
  transform: scaleX(0.2);
}
.metric[aria-pressed='true']::after {
  transform: scaleX(1);
}
.metric:is(:hover, [aria-pressed='true']),
.metric:is(:hover, [aria-pressed='true']) strong {
  color: var(--rc-accent-ink);
}
.metric .rc-skeleton {
  width: 2ch;
}

.plot {
  position: relative;
  margin: 16px var(--rc-panel-pad);
  border-radius: calc(10px * var(--mower-corner-scale, 1));
  corner-shape: var(--mower-corner-shape, round);
  border: 1px solid var(--mower-divider, var(--rc-line));
  background: var(--mower-control-surface, var(--rc-fill));
  padding: 6px 8px;
}
.plot:focus-within {
  outline: 2px solid var(--rc-accent);
  outline-offset: 2px;
}
.plot__chart {
  height: clamp(210px, 22cqi, 280px);
  width: 100%;
}
.metric:active {
  transform: scale(0.98);
}
.metric__value small {
  font-size: 13px;
}
@container activity (740px < width <= 940px) {
  .metrics {
    grid-template-columns: 1fr 1fr 1.25fr 1fr;
  }
}
@container activity (max-width:740px) {
  .metrics {
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 4px 14px;
  }
  .metric {
    min-height: 44px;
    padding: 8px 0;
    gap: 1px 5px;
  }
  .metric__value strong {
    font-size: 22px;
    line-height: 27px;
  }
  .metric__label,
  .metric__value small {
    font-size: 12px;
  }
  .plot {
    margin-block: 12px;
    padding: 0;
  }
  .plot__chart {
    height: 200px;
  }
}
@container activity (max-width:420px) {
  .metrics {
    grid-template-columns: calc(50% + 12px) minmax(0, 1fr);
    column-gap: 12px;
  }
  .metric__value strong {
    font-size: 19px;
  }
}
@container activity (max-width:350px) {
  .metrics.has-long strong {
    font-size: 16px;
  }
}
@container activity (width < 330px) {
  .metrics.has-long small {
    position: absolute;
    clip-path: inset(50%);
  }
}
</style>
