<script setup>
import { smoothScrollIntoView } from '@/utils/smoothScroll'
import { computed, onActivated, onDeactivated, onMounted, onUnmounted, ref, watch } from 'vue'
import { storeToRefs } from 'pinia'
import AddOutline from '@vicons/ionicons5/es/AddOutline'
import { useConfigStore } from '@/stores/config'
import { useMowerStore } from '@/stores/mower'
import { WEEKDAYS } from '@/utils/maa_weekly_plan'
import { longTaskConflictTime, longTaskWindowConflicts } from '@/utils/longTaskWindows'
import { dragEdge, dragWindow, pieceEdges } from '@/utils/longTaskDrag'
import {
  effectiveLongTaskWindows,
  formatClock,
  longTaskDaySegments,
  longTaskTypes
} from '@/configuration/taskState'
import SettingsNote from '@/configuration/kit/SettingsNote.vue'
import TaskField from '@/configuration/kit/TaskField.vue'
import TaskFields from '@/configuration/kit/TaskFields.vue'
import LongTaskParameters from './LongTaskParameters.vue'
import LongTaskWeek from './LongTaskWeek.vue'
import WeekdayToggle from './WeekdayToggle.vue'

// 空闲长任务：先安排一周中的执行时段，再调整各类任务的配置。
// 有冲突的时段编辑只保存在草稿中，修正冲突前继续使用上次保存的计划。
const config_store = useConfigStore()
const { maa_long_task_type, maa_long_task_weekly_windows } = storeToRefs(config_store)

const everyDay = WEEKDAYS.map((_, day) => day)
const validTime = (value) => /^(?:[01]?[0-9]|2[0-3]):[0-5][0-9]$/.test(value)
const savedTimeWindows = computed(() => effectiveLongTaskWindows(config_store))
const draft = ref(null)
const timeWindows = computed(() => draft.value?.windows ?? savedTimeWindows.value)
const defaultTaskType = computed(() => draft.value?.defaultType ?? maa_long_task_type.value)
// 在本周安排中拖动色块时先只改显示：本周安排、冲突和下方的时间一起跟着变，松手后才保存。
const dragPreview = ref(null)
let dragOrigin = null
const shownWindows = computed(() => {
  const preview = dragPreview.value
  if (!preview) return timeWindows.value
  return timeWindows.value.map((window, index) =>
    index === preview.row
      ? { ...window, start: formatClock(preview.start), end: formatClock(preview.end) }
      : window
  )
})
const conflicts = computed(() => longTaskWindowConflicts(shownWindows.value, defaultTaskType.value))
const conflictCells = computed(() => {
  return new Set(
    conflicts.value.flatMap(({ left, right }) =>
      [left, right].map(({ row, day }) => `${row}:${day}`)
    )
  )
})

watch([maa_long_task_weekly_windows, maa_long_task_type], () => (draft.value = null), {
  flush: 'sync'
})

function updatePlan(windows, defaultType, changedWindows) {
  if (longTaskWindowConflicts(windows, defaultType).length) {
    draft.value = { windows, defaultType, changedWindows }
    return
  }
  draft.value = null
  if (changedWindows) maa_long_task_weekly_windows.value = windows
  maa_long_task_type.value = defaultType
}

function updateDefaultType(value) {
  updatePlan(timeWindows.value, value, draft.value?.changedWindows ?? false)
}

function addTimeWindow() {
  updatePlan(
    [...timeWindows.value, { start: '8:00', end: '12:00', weekdays: [] }],
    defaultTaskType.value,
    true
  )
}

function removeTimeWindow(index) {
  focusRow.value = null
  updatePlan(
    timeWindows.value.filter((_, i) => i !== index),
    defaultTaskType.value,
    true
  )
}

function updateWindow(index, update) {
  updatePlan(
    timeWindows.value.map((window, i) => (i === index ? { ...window, ...update } : window)),
    defaultTaskType.value,
    true
  )
}

function updateTimeWindow(index, field, value) {
  if (validTime(value)) updateWindow(index, { [field]: value })
}

function toggleWeekday(index, day) {
  const days = timeWindows.value[index].weekdays
  const checked = !days.includes(day)
  updateWindow(index, {
    weekdays: everyDay.filter((weekday) => (weekday === day ? checked : days.includes(weekday)))
  })
}

function allDaysSelected(window) {
  return everyDay.every((day) => window.weekdays.includes(day))
}

function clockMinute(time) {
  const [hour, minute] = time.split(':').map(Number)
  return hour * 60 + minute
}

// 时间选择器按 H:mm 严格解析：已保存的 08:05、00:00 这类带前导零的时间去掉前导零后再显示，
// 否则选择器会显示为空。保存的值只在用户修改时改变。
function pickerTime(value) {
  return validTime(value) ? String(value).replace(/^0(\d)/, '$1') : null
}

const taskOptions = longTaskTypes.map(({ label, value }) => ({ label, value }))
const windowTaskOptions = computed(() => [
  { label: `跟随默认 · ${taskLabel(defaultTaskType.value) || '未选择'}`, value: 'default' },
  ...taskOptions
])
const editingType = ref(null)
const parameterType = computed({
  get: () => editingType.value ?? maa_long_task_type.value,
  set: (value) => (editingType.value = value)
})

function taskLabel(type) {
  return taskOptions.find((option) => option.value === type)?.label ?? type
}

function kindOf(window) {
  return window.task_type && window.task_type !== 'default'
    ? window.task_type
    : defaultTaskType.value
}

function describeConflict(conflict) {
  const { left, right } = conflict
  return (
    `${longTaskConflictTime(conflict, WEEKDAYS)}，` +
    `第${left.row + 1}段「${taskLabel(left.kind)}」与第${right.row + 1}段「${taskLabel(right.kind)}」重叠。`
  )
}

// 执行时段下方是各类长任务的配置；时段的“配置”选中这段的任务并滚到配置处。
const parametersSection = ref(null)

function configureWindow(window) {
  editingType.value = kindOf(window)
  smoothScrollIntoView(parametersSection.value)
}

// 本周安排：同一天里同一任务重叠或相接的时段合成一块，并记下来自哪几段；
// 不同任务重叠的块标为冲突。每类任务的颜色固定，增删时段或星期时颜色不会对调。
const kindColors = {
  rogue: 'var(--mower-primary)',
  garrison: 'var(--mower-info)',
  sss: 'var(--mower-warning)',
  copilot: '#5b6ee1',
  paradox: '#8a63d2',
  rcl: '#d65a8a',
  ra: '#1fa3b8',
  sf: '#7d8aa3'
}

// 每一块的两条边和整块分别对应哪一段时段：拖动边改那一段的开始或停止时间，
// 只由一段组成且不跨天的块可以整段移动。合并了几段的块，两条边各属于画出它的那一段。
function blockEdges(windows, block) {
  const edges = (piece) => {
    const window = windows[piece.row]
    return pieceEdges(clockMinute(window.start), clockMinute(window.end), piece)
  }
  const first = block.pieces.find((piece) => piece.start === block.start && edges(piece).start)
  const last = block.pieces.findLast((piece) => piece.end === block.end && edges(piece).end)
  const only = block.pieces.length === 1 ? block.pieces[0] : null
  return {
    startEdge: first ? { row: first.row, piece: { start: first.start, end: first.end } } : null,
    endEdge: last ? { row: last.row, piece: { start: last.start, end: last.end } } : null,
    moveRow: only && edges(only).move ? only.row : null
  }
}

function dayBlocks(day) {
  const windows = shownWindows.value
  const blocks = []
  const open = new Map()
  for (const piece of longTaskDaySegments(windows, day, defaultTaskType.value)) {
    const current = open.get(piece.kind)
    if (current && piece.start <= current.end) {
      current.end = Math.max(current.end, piece.end)
      current.pieces.push(piece)
      if (!current.rows.includes(piece.row)) current.rows.push(piece.row)
      continue
    }
    const block = {
      kind: piece.kind,
      start: piece.start,
      end: piece.end,
      rows: [piece.row],
      pieces: [piece]
    }
    open.set(piece.kind, block)
    blocks.push(block)
  }
  return blocks.map(({ pieces, ...block }) => ({
    ...block,
    ...blockEdges(windows, { ...block, pieces }),
    conflict: blocks.some(
      (other) => other.kind !== block.kind && other.start < block.end && block.start < other.end
    )
  }))
}

function onDrag({ row, mode, minute, delta, piece }) {
  const window = timeWindows.value[row]
  if (!window) return
  if (dragOrigin?.row !== row) {
    dragOrigin = { row, start: clockMinute(window.start), end: clockMinute(window.end) }
  }
  const { start, end } = dragOrigin
  const next =
    mode === 'move' ? dragWindow(start, end, delta) : dragEdge(start, end, mode, minute, piece)
  dragPreview.value = { row, ...next }
}

function onDragEnd(commit) {
  const preview = dragPreview.value
  const origin = dragOrigin
  dragPreview.value = null
  dragOrigin = null
  if (!commit || !preview) return
  if (origin && preview.start === origin.start && preview.end === origin.end) return
  updateWindow(preview.row, {
    start: formatClock(preview.start),
    end: formatClock(preview.end)
  })
}

const weekBlocks = computed(() => everyDay.map(dayBlocks))
const legend = computed(() => {
  const kinds = []
  for (const blocks of weekBlocks.value) {
    for (const block of blocks) if (!kinds.includes(block.kind)) kinds.push(block.kind)
  }
  return kinds.map((kind) => ({
    kind,
    label: taskLabel(kind) || '未选择任务',
    color: kindColors[kind] ?? '#7d8aa3'
  }))
})

function colorOf(kind) {
  return kindColors[kind] ?? '#7d8aa3'
}

const mower = useMowerStore()
const clockAvailable = ref(true)
const hostClock = computed(() => (clockAvailable.value ? mower.host_clock : null))
let clock
async function refreshClock() {
  try {
    await mower.get_running()
    clockAvailable.value = true
  } catch {
    clockAvailable.value = false
  }
}

function startClock() {
  clearInterval(clock)
  void refreshClock()
  clock = setInterval(refreshClock, 60000)
}
onMounted(startClock)
onActivated(startClock)
onDeactivated(() => clearInterval(clock))
onUnmounted(() => clearInterval(clock))
const week = computed(() =>
  everyDay.map((day) => {
    const blocks = weekBlocks.value[day].map((block) => ({
      ...block,
      color: colorOf(block.kind),
      title: taskLabel(block.kind) || '未选择任务'
    }))
    const text = blocks.length
      ? blocks
          .map(
            (block) =>
              `${formatClock(block.start)}–${block.end >= 1440 ? '24:00' : formatClock(block.end)} ${block.title}`
          )
          .join('、')
      : '不运行'
    return { day, name: WEEKDAYS[day], blocks, label: `${WEEKDAYS[day]}：${text}` }
  })
)
const hasActiveWindow = computed(() => timeWindows.value.some((window) => window.weekdays.length))

// 本周安排与下方的时段互相对应：指向一块时，组成它的时段高亮；指向或聚焦一段时，它的色块高亮。
const focusRow = ref(null)
const windowList = ref(null)

function revealWindow(row) {
  const item = windowList.value?.children?.[row]
  if (!item) return
  smoothScrollIntoView(item, { block: 'nearest' })
}
</script>

<template>
  <div class="long-tasks">
    <TaskFields>
      <TaskField label="默认任务" hint="时段选择“跟随默认”时执行这项任务">
        <n-select
          :value="defaultTaskType"
          :options="taskOptions"
          :consistent-menu-width="false"
          placeholder="选择任务"
          aria-label="默认任务类型"
          @update:value="updateDefaultType"
        />
      </TaskField>
    </TaskFields>

    <section class="long-task-section" aria-labelledby="long-task-week-title">
      <div class="long-task-section-head">
        <h4 id="long-task-week-title" class="long-task-section-title">本周安排</h4>
        <help-text label="执行时段说明">
          拖动色块两端可以调整开始或停止时间，拖动整块可以平移，以 15
          分钟为单位；改的是这一段时段，它选中的每一天一起变化。按运行 Mower
          的电脑时间。同一任务的时段重叠或相接时合并，不同任务的时段不能重叠；起止相同表示全天，停止早于开始表示运行到次日。
        </help-text>
        <ul v-if="legend.length" class="long-task-legend" aria-label="任务颜色">
          <li v-for="item in legend" :key="item.kind">
            <span class="long-task-legend-dot" :style="{ background: item.color }" />
            {{ item.label }}
          </li>
        </ul>
      </div>
      <LongTaskWeek
        :days="week"
        :today="hostClock?.weekday ?? null"
        :now="hostClock?.minute_of_day ?? null"
        :focus="focusRow"
        aria-label="本周安排"
        @focus="focusRow = $event"
        @select="revealWindow"
        @drag="onDrag"
        @dragend="onDragEnd"
      />
    </section>

    <section class="long-task-section" aria-labelledby="long-task-window-title">
      <div class="long-task-section-head">
        <h4 id="long-task-window-title" class="long-task-section-title">时段</h4>
        <span v-if="timeWindows.length" class="long-task-section-count">
          {{ timeWindows.length }} 段
        </span>
        <n-button
          size="small"
          secondary
          type="primary"
          class="long-task-add"
          aria-label="添加执行时段"
          @click="addTimeWindow"
        >
          <template #icon><n-icon :component="AddOutline" /></template>
          添加时段
        </n-button>
      </div>
      <ul
        v-if="timeWindows.length"
        ref="windowList"
        class="long-task-windows"
        aria-label="空闲长任务周计划"
      >
        <li
          v-for="(window, index) in shownWindows"
          :key="index"
          class="long-task-window"
          :class="{ 'long-task-window--focused': focusRow === index }"
          :style="{ '--weekday-color': colorOf(kindOf(window)) }"
          @mouseenter="focusRow = index"
          @mouseleave="focusRow = null"
          @focusin="focusRow = index"
          @focusout="focusRow = null"
        >
          <div class="long-task-window-time">
            <n-time-picker
              size="small"
              format="H:mm"
              placeholder="开始"
              :formatted-value="pickerTime(window.start)"
              :aria-label="`第${index + 1}段开始时间`"
              @update:formatted-value="updateTimeWindow(index, 'start', $event)"
            />
            <span class="long-task-window-dash" aria-hidden="true">–</span>
            <n-time-picker
              size="small"
              format="H:mm"
              placeholder="停止"
              :formatted-value="pickerTime(window.end)"
              :aria-label="`第${index + 1}段停止时间`"
              @update:formatted-value="updateTimeWindow(index, 'end', $event)"
            />
            <span
              v-if="clockMinute(window.end) === clockMinute(window.start)"
              class="long-task-window-tag"
              >全天</span
            >
            <span
              v-else-if="clockMinute(window.end) < clockMinute(window.start)"
              class="long-task-window-tag"
              >次日</span
            >
          </div>
          <div class="long-task-window-days" role="group" :aria-label="`第${index + 1}段星期`">
            <WeekdayToggle
              v-for="day in everyDay"
              :key="day"
              :selected="window.weekdays.includes(day)"
              :conflict="conflictCells.has(`${index}:${day}`)"
              :label="`第${index + 1}段${WEEKDAYS[day]}`"
              @toggle="toggleWeekday(index, day)"
            >
              {{ WEEKDAYS[day].slice(1) }}
            </WeekdayToggle>
            <n-checkbox
              class="long-task-window-everyday"
              size="small"
              :checked="allDaysSelected(window)"
              :indeterminate="window.weekdays.length > 0 && !allDaysSelected(window)"
              :aria-label="`第${index + 1}段每天执行`"
              @update:checked="updateWindow(index, { weekdays: $event ? everyDay.slice() : [] })"
            >
              每天
            </n-checkbox>
          </div>
          <n-select
            class="long-task-window-kind"
            size="small"
            :value="window.task_type ?? 'default'"
            :options="windowTaskOptions"
            :consistent-menu-width="false"
            :aria-label="`第${index + 1}段任务类型`"
            @update:value="updateWindow(index, { task_type: $event === 'default' ? null : $event })"
          />
          <div class="long-task-window-actions">
            <n-button
              type="primary"
              size="small"
              quaternary
              :aria-label="`配置第${index + 1}段任务`"
              @click="configureWindow(window)"
            >
              配置
            </n-button>
            <n-button
              type="error"
              size="small"
              quaternary
              :aria-label="`删除第${index + 1}段`"
              @click="removeTimeWindow(index)"
            >
              删除
            </n-button>
          </div>
        </li>
      </ul>
      <SettingsNote v-if="conflicts.length" type="error">
        <template v-if="conflicts.length === 1">{{ describeConflict(conflicts[0]) }}</template>
        <template v-else>有 {{ conflicts.length }} 处时段冲突。</template>
        修正冲突前继续使用上次保存的计划。
        <details v-if="conflicts.length > 1" class="window-conflict-details">
          <summary>查看冲突时段</summary>
          <ul>
            <li v-for="(conflict, index) in conflicts" :key="index">
              {{ describeConflict(conflict) }}
            </li>
          </ul>
        </details>
      </SettingsNote>
      <p v-if="!hasActiveWindow" class="long-task-empty">
        未选执行时段，空闲长任务暂停自动执行。添加时段并选择星期后开始安排。
      </p>
    </section>
    <section
      ref="parametersSection"
      class="long-task-section long-task-config"
      aria-labelledby="long-task-config-title"
    >
      <div class="long-task-section-head">
        <h4 id="long-task-config-title" class="long-task-section-title">长任务配置</h4>
      </div>
      <TaskFields>
        <TaskField
          label="任务"
          help="各类任务的配置分别保存；点击时段的“配置”可以直接打开对应任务。"
        >
          <n-select
            v-model:value="parameterType"
            :options="taskOptions"
            :consistent-menu-width="false"
            placeholder="选择任务"
            aria-label="配置类型"
          />
        </TaskField>
      </TaskFields>
      <div class="long-task-parameters">
        <LongTaskParameters :task-type="parameterType" />
      </div>
    </section>
  </div>
</template>

<style scoped>
.long-tasks {
  display: grid;
  gap: 28px;
  min-width: 0;
  container: long-task-panel / inline-size;
}

/* 点“配置”滚到这里时，留出固定在页面顶部的任务标题的高度。 */
.long-task-config {
  scroll-margin-top: 96px;
}

.long-task-section {
  display: grid;
  gap: 10px;
  min-width: 0;
}

.long-task-section-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 10px;
  min-height: 28px;
  padding-inline: 2px;
}

.long-task-section-title {
  margin: 0;
  color: var(--mower-text);
  font-size: 14px;
  font-weight: 600;
  line-height: 22px;
}

.long-task-section-count {
  color: var(--mower-text-muted);
  font-size: 12.5px;
}

.long-task-legend {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 14px;
  margin: 0 0 0 auto;
  padding: 0;
  color: var(--mower-text-muted);
  font-size: 12px;
  list-style: none;
}

.long-task-legend li {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.long-task-legend-dot {
  width: 8px;
  height: 8px;
  border-radius: 2px;
}

.long-task-add {
  margin-left: auto;
}

/* 时段列表：与设置行相同的带边框表面，一段一行；星期按钮使用这段任务在本周安排中的颜色。 */
.long-task-windows {
  margin: 0;
  padding: 0;
  border: 1px solid var(--settings-border);
  border-radius: var(--settings-radius);
  corner-shape: var(--mower-corner-shape);
  background: var(--mower-surface);
  list-style: none;
  container: long-task-windows / inline-size;
}

.long-task-window {
  position: relative;
  display: grid;
  grid-template-columns: auto auto minmax(150px, 1fr) auto;
  grid-template-areas: 'time days kind actions';
  align-items: center;
  gap: 10px 18px;
  padding: 11px 10px 11px 16px;
  transition: background-color 120ms ease;
}

.long-task-window + .long-task-window {
  border-top: 1px solid var(--settings-border);
}

.long-task-window--focused {
  background: color-mix(in srgb, var(--mower-control-hover) 60%, transparent);
}

.long-task-window:first-child {
  border-top-left-radius: inherit;
  border-top-right-radius: inherit;
}

.long-task-window:last-child {
  border-bottom-left-radius: inherit;
  border-bottom-right-radius: inherit;
}

.long-task-window-time {
  display: flex;
  grid-area: time;
  align-items: center;
  gap: 6px;
}

.long-task-window-time .n-time-picker {
  width: 88px;
}

.long-task-window-dash {
  color: var(--mower-text-muted);
}

.long-task-window-tag {
  padding: 0 7px;
  border-radius: 999px;
  background: var(--mower-control-surface);
  color: var(--mower-text-muted);
  font-size: 12px;
  line-height: 20px;
  white-space: nowrap;
}

.long-task-window-days {
  display: flex;
  flex-wrap: wrap;
  grid-area: days;
  align-items: center;
  gap: 4px;
}

.long-task-window-everyday {
  margin-left: 6px;
  white-space: nowrap;
}

.long-task-window-kind {
  grid-area: kind;
  min-width: 0;
}

.long-task-window-actions {
  display: flex;
  grid-area: actions;
  align-items: center;
  justify-content: flex-end;
}

/* 内容区较窄时一段分两行：上面是时间和任务，下面是星期和操作。 */
@container long-task-windows (max-width: 860px) {
  .long-task-window {
    grid-template-columns: auto minmax(0, 1fr);
    grid-template-areas: 'time kind' 'days actions';
  }

  .long-task-window-kind {
    justify-self: end;
    width: 100%;
    max-width: 300px;
  }
}

@container long-task-windows (max-width: 520px) {
  .long-task-window {
    grid-template-columns: minmax(0, 1fr);
    grid-template-areas: 'time' 'kind' 'days' 'actions';
    padding-left: 16px;
  }

  .long-task-window-kind {
    justify-self: stretch;
    width: 100%;
  }

  .long-task-window-actions {
    justify-content: flex-start;
    margin-left: -8px;
  }
}

.window-conflict-details {
  margin-top: 4px;
}

.window-conflict-details summary {
  cursor: pointer;
}

.window-conflict-details ul {
  margin: 4px 0 0;
  padding-inline-start: 20px;
}

.long-task-empty {
  margin: 0;
  padding-inline: 2px;
  color: var(--mower-text-muted);
  font-size: 13px;
}

/* 各类长任务的配置仍是表单：放进与设置行相同的带边框表面，和上方的任务选择一致。 */
.long-task-parameters {
  container: long-task-parameters / inline-size;
  padding: 16px var(--settings-row-inline);
  border: 1px solid var(--settings-border);
  border-radius: var(--settings-radius);
  corner-shape: var(--mower-corner-shape);
  background: var(--mower-surface);
}

@media (prefers-reduced-motion: reduce) {
  .long-task-window {
    transition: none;
  }
}
</style>
