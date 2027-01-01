<script setup>
import { storeToRefs } from 'pinia'
import { computed, nextTick, ref, watch } from 'vue'
import draggable from 'vuedraggable'
import '@/styles/drag.css'
import { normalizeSortablePreview } from '@/utils/sortablePreview'
import { useConfigStore } from '@/stores/config'
import { useGameWeekdayIndex } from '@/composables/gameWeekday'
import { itemIconUrl } from '@/utils/itemIconUrl'
import WeeklyPlanDayCell from './WeeklyPlanDayCell.vue'
import {
  WEEKDAYS,
  buildTableStageOptions,
  createStageOption,
  isStageAvailableOnWeekday,
  mergeTableStageOrder,
  reorderWeeklyPlanStages,
  setStageForWeekday,
  splitStageInventoryLabel
} from '@/utils/maa_weekly_plan'

const dragAnimation =
  typeof window !== 'undefined' && window.matchMedia?.('(prefers-reduced-motion: reduce)').matches
    ? 0
    : 180
const props = defineProps({
  stageOrder: {
    type: Array,
    default: () => []
  },
  latestActivityOptions: {
    type: Array,
    default: () => []
  },
  // 给出关卡主要掉落的材料名，在关卡名前画图标。
  stageIcons: {
    type: Function,
    default: () => []
  },
  stageStock: {
    type: Function,
    default: () => []
  },
  renderStageOption: Function,
  filterStageByAvailability: {
    type: Boolean,
    default: true
  }
})
const emit = defineEmits(['update:stageOrder'])

function preserveDragRowLayout({ item }) {
  const normalized = normalizeSortablePreview({ item })
  if (!normalized) return
  const { content: floating, scale } = normalized
  const sourceStyle = getComputedStyle(item)
  floating.style.font = sourceStyle.font
  floating.style.height = `${item.getBoundingClientRect().height / scale}px`
  Array.from(item.cells).forEach((cell, index) => {
    const target = floating.cells[index]
    target.style.width = `${cell.getBoundingClientRect().width / scale}px`
    target.style.boxSizing = 'border-box'
  })
}

const store = useConfigStore()
const { maa_weekly_plan } = storeToRefs(store)

const manuallyAddedOptions = ref([])
const stageToAdd = ref(null)

const currentWeekdayIndex = useGameWeekdayIndex()

const availableStageOptions = computed(() =>
  buildTableStageOptions(
    props.latestActivityOptions,
    maa_weekly_plan.value,
    manuallyAddedOptions.value
  ).map((option) => {
    const { stageLabel, inventoryLabel } = splitStageInventoryLabel(
      option.label,
      props.stageStock(option.value)
    )
    return {
      ...option,
      stageLabel,
      inventoryLabel,
      summary: [stageLabel, inventoryLabel, option.efficiencyHint].filter(Boolean).join(' · ')
    }
  })
)

const sortableStageOptions = computed({
  get: () =>
    mergeTableStageOrder(
      availableStageOptions.value,
      props.stageOrder,
      props.latestActivityOptions.map((option) => option.value)
    ),
  set: (options) => {
    const order = mergeTableStageOrder(
      options,
      options.map((option) => option.value)
    )
    emit(
      'update:stageOrder',
      order.map((option) => option.value)
    )
  }
})

const priorityOrder = computed(() => sortableStageOptions.value.map((option) => option.value))

watch(
  priorityOrder,
  (order) => {
    if (JSON.stringify(order) !== JSON.stringify(props.stageOrder)) {
      emit('update:stageOrder', order)
    }
  },
  { immediate: true }
)

function dayPlan(weekday) {
  return maa_weekly_plan.value.find((plan) => plan.weekday === weekday)
}

function isToday(weekday) {
  return WEEKDAYS[currentWeekdayIndex.value] === weekday
}

function isSelected(stage, weekday) {
  const stages = dayPlan(weekday)?.stage
  return Array.isArray(stages) && stages.includes(stage)
}

function isUnavailable(stage, weekday) {
  return props.filterStageByAvailability && !isStageAvailableOnWeekday(stage, weekday)
}

function canToggle(stage, weekday) {
  return !isUnavailable(stage, weekday) || isSelected(stage, weekday)
}

function toggleStage(stage, weekday) {
  if (!canToggle(stage, weekday)) {
    return
  }
  setStageForWeekday(
    maa_weekly_plan.value,
    weekday,
    stage,
    !isSelected(stage, weekday),
    priorityOrder.value
  )
}

function selectableDays(stage) {
  return WEEKDAYS.filter((weekday) => !isUnavailable(stage, weekday))
}

function selectedDayCount(stage) {
  return selectableDays(stage).filter((weekday) => isSelected(stage, weekday)).length
}

function toggleStageForAllDays(stage) {
  const days = selectableDays(stage)
  const shouldSelect = selectedDayCount(stage) !== days.length
  for (const weekday of days) {
    setStageForWeekday(maa_weekly_plan.value, weekday, stage, shouldSelect, priorityOrder.value)
  }
}

function createTableStage(label) {
  return createStageOption(label, store.stage_plan_runner)
}

function addStageRow(value) {
  if (typeof value !== 'string') {
    return
  }
  const option = createTableStage(value)
  if (!availableStageOptions.value.some((item) => item.value === option.value)) {
    const currentOptions = [...sortableStageOptions.value]
    currentOptions.splice(1, 0, option)
    manuallyAddedOptions.value = [...manuallyAddedOptions.value, option]
    sortableStageOptions.value = currentOptions
  }
  stageToAdd.value = null
}

async function applyStageOrder() {
  await nextTick()
  reorderWeeklyPlanStages(maa_weekly_plan.value, priorityOrder.value)
}
</script>

<template>
  <div class="table-editor">
    <div class="table-editor-toolbar">
      <n-select
        v-model:value="stageToAdd"
        class="stage-row-input task-field-control"
        filterable
        tag
        clearable
        placeholder="输入关卡并回车，添加表格行"
        :options="sortableStageOptions"
        :render-label="renderStageOption"
        :menu-props="{ class: 'weekly-stage-menu' }"
        :virtual-scroll="false"
        :on-create="createTableStage"
        @update:value="addStageRow"
      />
      <span class="table-editor-hint">可拖动把手调整关卡顺序</span>
    </div>

    <div class="task-table-wrap">
      <table class="task-table">
        <thead>
          <tr>
            <th class="select-all-column">全选</th>
            <th class="stage-column">关卡</th>
            <th
              v-for="weekday in WEEKDAYS"
              :key="weekday"
              class="day-column"
              :class="{ 'today-header': isToday(weekday) }"
            >
              {{ weekday.slice(1) }}
              <span
                v-if="isToday(weekday)"
                class="today-dot"
                role="img"
                aria-label="今天"
                data-tip="今天"
              ></span>
            </th>
          </tr>
        </thead>
        <draggable
          v-model="sortableStageOptions"
          tag="tbody"
          item-key="value"
          handle=".stage-drag-handle"
          :animation="dragAnimation"
          easing="cubic-bezier(0.2, 0, 0, 1)"
          :force-fallback="true"
          :fallback-on-body="true"
          :fallback-tolerance="5"
          ghost-class="mower-drag-ghost"
          chosen-class="mower-drag-chosen"
          fallback-class="mower-drag-fallback"
          @start="preserveDragRowLayout"
          @end="applyStageOrder"
        >
          <template #item="{ element: option }">
            <tr>
              <td class="select-all-column">
                <n-checkbox
                  class="stage-all-days"
                  :checked="selectedDayCount(option.value) === selectableDays(option.value).length"
                  :indeterminate="
                    selectedDayCount(option.value) > 0 &&
                    selectedDayCount(option.value) < selectableDays(option.value).length
                  "
                  :aria-label="`全选 ${option.summary}`"
                  @update:checked="toggleStageForAllDays(option.value)"
                />
              </td>
              <td class="stage-column">
                <div class="stage-label" :data-tip="option.summary">
                  <button
                    type="button"
                    class="stage-drag-handle"
                    :aria-label="`拖动调整 ${option.summary} 的优先级`"
                    data-tip="拖动调整上下顺序"
                  >
                    ⋮⋮
                  </button>
                  <span
                    class="stage-icons"
                    :class="{ 'stage-icons--pair': stageIcons(option.value).length > 1 }"
                    aria-hidden="true"
                  >
                    <img
                      v-for="name in stageIcons(option.value)"
                      :key="name"
                      class="weekly-stage-icon"
                      :src="itemIconUrl(name)"
                      alt=""
                      draggable="false"
                      loading="lazy"
                    />
                  </span>
                  <span class="stage-name">
                    <span class="stage-name-main">{{ option.stageLabel }}</span>
                    <span v-if="option.inventoryLabel" class="stage-inventory">
                      {{ option.inventoryLabel }}
                    </span>
                    <span v-if="option.efficiencyHint" class="stage-efficiency">
                      {{ option.efficiencyHint }}
                    </span>
                  </span>
                </div>
              </td>
              <WeeklyPlanDayCell
                v-for="weekday in WEEKDAYS"
                :key="`${option.value}-${weekday}`"
                :selected="isSelected(option.value, weekday)"
                :unavailable="isUnavailable(option.value, weekday)"
                :disabled="!canToggle(option.value, weekday)"
                :label="`${weekday}${isSelected(option.value, weekday) ? '取消' : '选择'}${option.summary}`"
                @toggle="toggleStage(option.value, weekday)"
              >
                打
              </WeeklyPlanDayCell>
            </tr>
          </template>
        </draggable>
      </table>
    </div>
  </div>
</template>

<style scoped lang="scss">
.table-editor {
  min-width: 0;
}

.table-editor-toolbar {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 10px;
}

.stage-row-input {
  width: min(300px, 100%);
}

.table-editor-hint {
  color: var(--n-text-color-3);
  font-size: 12px;
  text-wrap: pretty;
}

.task-table-wrap {
  max-height: 520px;
  overflow: auto;
  border-radius: calc(10px * var(--mower-corner-scale));
  corner-shape: var(--mower-corner-shape);
  box-shadow:
    0 0 0 1px rgba(0, 0, 0, 0.06),
    0 4px 12px rgba(0, 0, 0, 0.04);
}

.task-table {
  width: 100%;
  min-width: 344px;
  border-collapse: separate;
  border-spacing: 0;
  table-layout: fixed;

  thead {
    position: sticky;
    top: 0;
    z-index: 2;
    background: var(--n-color, #fff);
  }

  thead > tr:first-child th {
    height: 40px;
    font-weight: 600;
  }

  tbody tr:last-child td {
    box-shadow: inset -1px 0 0 rgba(0, 0, 0, 0.06);
  }
}

.task-table th,
.task-table td,
.mower-drag-fallback > td {
  padding: 0;
  text-align: center;
  vertical-align: middle;
  box-shadow: inset -1px -1px 0 rgba(0, 0, 0, 0.06);
}

.select-all-column {
  width: 44px;
}

td.select-all-column {
  position: relative;
}

.stage-all-days {
  position: absolute;
  inset: 0;
  align-items: center;
  justify-content: center;
}

.stage-column {
  width: 34%;
  text-align: left !important;
}

th.stage-column {
  padding-left: 10px;
}

.today-header {
  color: #d03050;
}

.today-dot {
  display: inline-block;
  width: 5px;
  height: 5px;
  margin-left: 2px;
  border-radius: 50%;
  background: #d03050;
  vertical-align: 2px;
}

.stage-label {
  display: flex;
  align-items: center;
  gap: 4px;
  min-height: 44px;
  padding: 2px 8px 2px 2px;
  line-height: 1.35;
  text-align: left;
  word-break: break-word;
}

/* 关卡的主要掉落图标放大排在名称左侧；没有图标的关卡也留出这一格，各行的名称对齐。
   芯片关的两种芯片缩小一些叠放。 */
.stage-icons {
  display: inline-flex;
  flex: none;
  align-items: center;
  justify-content: center;
  width: 32px;
  height: 32px;
}

.stage-icons .weekly-stage-icon {
  width: 28px;
  height: 28px;
  margin: 0;
}

.stage-icons--pair .weekly-stage-icon {
  width: 22px;
  height: 22px;
}

.stage-icons--pair .weekly-stage-icon + .weekly-stage-icon {
  margin-left: -12px;
}

.stage-name {
  min-width: 0;
  flex: 1;
  white-space: normal;
  overflow-wrap: anywhere;
}

.stage-name-main,
.stage-efficiency,
.stage-inventory {
  display: block;
}

.stage-inventory,
.stage-efficiency {
  color: var(--mower-supporting-ink);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  word-break: keep-all;
}

.stage-drag-handle {
  width: 40px;
  min-width: 40px;
  height: 40px;
  padding: 0;
  border: 0;
  color: rgba(128, 128, 128, 0.7);
  background: transparent;
  cursor: grab;
  touch-action: none;
  user-select: none;
  transition-property: color, background-color, transform;
  transition-duration: 120ms;
  transition-timing-function: cubic-bezier(0.2, 0, 0, 1);

  &:hover {
    color: inherit;
    background: rgba(128, 128, 128, 0.08);
  }

  &:active {
    transform: scale(0.96);
    cursor: grabbing;
  }
}

@media (prefers-reduced-motion: reduce) {
  .task-table tbody > tr {
    transition-duration: 0ms !important;
  }
}

@media (max-width: 600px) {
  .table-editor-toolbar {
    align-items: stretch;
    flex-direction: column;
  }

  .stage-row-input {
    width: 100%;
  }

  .task-table-wrap {
    max-height: 420px;
  }
}

@container weekly-plan (max-width: 560px) {
  .select-all-column {
    width: 36px;
  }

  .stage-column {
    width: 144px;
  }

  .day-column {
    white-space: nowrap;
  }

  .today-dot {
    display: block;
    margin: 0 auto;
  }

  .stage-label {
    display: grid;
    grid-template-columns: 26px 32px minmax(0, 1fr);
    gap: 0 3px;
    padding-right: 4px;
  }

  .stage-drag-handle {
    grid-row: 1 / 3;
    width: 26px;
    min-width: 26px;
  }

  .stage-name {
    display: contents;
  }

  .stage-name-main {
    word-break: keep-all;
  }

  .stage-inventory,
  .stage-efficiency {
    grid-column: 2 / -1;
  }
}
</style>
