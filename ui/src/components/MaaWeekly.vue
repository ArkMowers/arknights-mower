<script setup>
import { tipProps } from '@/utils/hoverTips'
import { storeToRefs } from 'pinia'
import { NTag, NCheckbox } from 'naive-ui'
import axios from 'axios'
import { computed, h, onBeforeUnmount, provide, ref, watch } from 'vue'
import { onFirstPanelVisit } from '@/composables/firstPanelVisit'
import { useConfigStore } from '@/stores/config'
import { useResourceVersionStore } from '@/stores/resourceVersion'
import { useGameDay } from '@/composables/gameWeekday'
import TaskField from '@/configuration/kit/TaskField.vue'
import TaskFields from '@/configuration/kit/TaskFields.vue'
import DailyIntervalField from '@/configuration/kit/DailyIntervalField.vue'
import GridOutline from '@vicons/ionicons5/es/GridOutline'
import ListOutline from '@vicons/ionicons5/es/ListOutline'
import OpenOutline from '@vicons/ionicons5/es/OpenOutline'
import DocumentTextOutline from '@vicons/ionicons5/es/DocumentTextOutline'
import { itemIconUrl } from '@/utils/itemIconUrl'
import {
  ANNIHILATION_STAGE,
  CHIP_STAGES,
  WEEKDAYS,
  buildStageOptions,
  createStageOption,
  formatStageLabel,
  formatStageStock,
  isStageAvailableOnWeekday,
  promoteChipStageOrder,
  reorderWeeklyPlanStages,
  setStageForWeekday,
  splitStageInventoryLabel
} from '@/utils/maa_weekly_plan'
import EventRerun from './EventRerun.vue'
import MaaWeeklyTable from './MaaWeeklyTable.vue'
import MaaStageInventory from './MaaStageInventory.vue'
import WeeklyPlanSelector from './WeeklyPlanSelector.vue'

const store = useConfigStore()
const {
  maa_weekly_plan,
  filterStageByAvailability,
  stage_plan_enable,
  event_rerun,
  stage_plan_runner,
  medicine_expire_days,
  medicine_use_all_date,
  maa_report_to_yituliu,
  maa_yituliu_id,
  maa_report_to_penguin,
  maa_penguin_id,
  ap_fallback,
  maa_weekly_plan_active
} = storeToRefs(store)

// 按方案保存的三项（每天的关卡、库存选关、活动结束后的切换）在标题旁写出当前方案名。
const planName = computed(() => maa_weekly_plan_active.value || '当前方案')
// 两处方案控件共用请求状态，避免切换方案时同时写入活动结束后的设置。
provide('weeklyPlanPending', ref(false))

// 列表与表格共用资源包中的活动关卡，包括预载复刻。
const latestActivityOptions = ref([])
const activityLoading = ref(false)
const activityError = ref('')
const resourceVersion = useResourceVersionStore()
let activityRequest = 0
onBeforeUnmount(() => {
  activityRequest += 1
})

async function loadOrundumEfficiency(request, options) {
  if (!options.some((option) => !option.preloaded && option.materials?.length)) return
  try {
    const { data } = await axios.get(`${import.meta.env.VITE_HTTP_URL}/stage/orundum-efficiency`)
    if (request !== activityRequest) return
    latestActivityOptions.value = options.map((option) => {
      const rate = data?.[option.value]
      if (option.preloaded || !Number.isFinite(rate) || rate <= 0) return option
      return { ...option, efficiencyHint: `搓玉 ${rate} 玉/理智` }
    })
  } catch {
    // 效率数据不可用时保留已加载的本地关卡和库存。
  }
}

async function loadLatestActivityStages() {
  const request = ++activityRequest
  activityLoading.value = true
  activityError.value = ''
  try {
    const response = await axios.get(`${import.meta.env.VITE_HTTP_URL}/stage/latest-activity`)
    if (request !== activityRequest) return
    latestActivityOptions.value = Array.isArray(response.data) ? response.data : []
    void loadOrundumEfficiency(request, latestActivityOptions.value)
  } catch {
    if (request !== activityRequest) return
    latestActivityOptions.value = []
    activityError.value = '活动关卡读取失败，请重新读取'
  } finally {
    if (request === activityRequest) activityLoading.value = false
  }
}

const { date: gameDate, weekdayIndex: currentWeekdayIndex } = useGameDay()
const panel = ref(null)
const { visited } = onFirstPanelVisit(panel, loadLatestActivityStages)
watch([gameDate, () => resourceVersion.info.current_version], () => {
  if (visited.value) void loadLatestActivityStages()
})

const copyDialogVisible = ref(false)
const copyStageValue = ref('')
const copySourceWeekday = ref('')
const copyTargetDays = ref([])
let copyDialogLongPressTimer = null
let copyDialogLongPressTriggered = false

const editorModeStorageKey = 'maa-weekly-plan-editor-mode'
const savedEditorMode = window.localStorage.getItem(editorModeStorageKey)
const editorMode = ref(savedEditorMode === 'table' ? 'table' : 'list')
const stageOrderStorageKey = 'maa-weekly-plan-table-stage-order'
const tableStageOrder = ref(loadSavedStageOrder())

function loadSavedStageOrder() {
  try {
    const order = JSON.parse(window.localStorage.getItem(stageOrderStorageKey) || '[]')
    return Array.isArray(order) ? order.filter((stage) => typeof stage === 'string') : []
  } catch {
    return []
  }
}

watch(tableStageOrder, (order) => {
  window.localStorage.setItem(stageOrderStorageKey, JSON.stringify(order))
})

function applyChipStageSelection() {
  tableStageOrder.value = promoteChipStageOrder(tableStageOrder.value)
  for (const plan of maa_weekly_plan.value) {
    for (const stage of CHIP_STAGES) {
      if (!filterStageByAvailability.value || isStageAvailableOnWeekday(stage, plan.weekday)) {
        setStageForWeekday(maa_weekly_plan.value, plan.weekday, stage, true, tableStageOrder.value)
      }
    }
  }
  reorderWeeklyPlanStages(maa_weekly_plan.value, tableStageOrder.value)
}

// 刷理智的内容自上而下，有关联的设置相邻：执行方式紧跟着这种方式自己的设置，再是间隔；当前方案
// 与它活动结束后的切换；每天的关卡；与每次吃药或体力阈值一起决定用药的理智药；复刻活动；内容最长的
// 库存选关放在最后，不把其他各组压到下面。每天的关卡和库存选关随方案保存，标题旁写出方案名。
// 周计划的两种视图：只改变编辑方式，不改变配置；用两个小图标按钮切换。
const editorModes = [
  { value: 'list', label: '列表', icon: ListOutline },
  { value: 'table', label: '表格', icon: GridOutline }
]
// 执行方式的每个选项写明由谁作战、有什么不同。
const runnerOptions = [
  { value: 'maa', label: 'MAA', description: '调用 MAA 作战，支持掉落上报与异常恢复' },
  { value: 'mower', label: 'Mower', description: 'Mower 内置的寻路与作战，不依赖 MAA' }
]
const prtsStages =
  'https://m.prts.wiki/w/%E5%85%B3%E5%8D%A1%E4%B8%80%E8%A7%88/%E8%B5%84%E6%BA%90%E6%94%B6%E9%9B%86'

watch(editorMode, (mode) => {
  if (mode === 'list' || mode === 'table') {
    window.localStorage.setItem(editorModeStorageKey, mode)
  }
})

const scheduledMedicineDate = computed({
  get() {
    const date = medicine_use_all_date.value
    return date && date >= gameDate.value ? date : null
  },
  set(date) {
    medicine_use_all_date.value = date
  }
})
// 用完理智药的那一天，MAA 不按每天的每次吃药、Mower 不按体力阈值限制用药。
const medicineDateHelp = computed(
  () =>
    `到这个游戏日（04:00 至次日 04:00）时允许使用所有理智药，不受每天的${
      stage_plan_runner.value === 'mower' ? '体力阈值' : '每次吃药'
    }限制，仍受关卡库存上限和任务时间限制；游戏日结束后自动清空。`
)

const stageOptions = computed(() =>
  buildStageOptions(latestActivityOptions.value, stage_plan_runner.value)
)

// 根据开关过滤关卡选项
function filteredStageOptions(weekday) {
  if (!filterStageByAvailability.value) {
    return stageOptions.value
  }
  return stageOptions.value.filter((opt) => isStageAvailableOnWeekday(opt.value, weekday))
}

function createTag(label) {
  return createStageOption(label, stage_plan_runner.value)
}

// 关卡的主要掉落：活动关来自资源包，其余关卡来自库存选关读到的关卡数据，当期剿灭是合成玉。
// 芯片关的两种芯片同样重要，都画出来；其他关卡只画最主要的一种。
const inventoryData = ref({ stages: [], inventory: {} })
const annihilation = { value: ANNIHILATION_STAGE, materials: [{ id: '4003', name: '合成玉' }] }
const stageDrops = computed(() => {
  const { stages, inventory } = inventoryData.value
  const drops = new Map()
  for (const option of [annihilation, ...stages, ...latestActivityOptions.value]) {
    const materials = (option?.materials ?? []).filter((item) => item?.name)
    if (typeof option?.value !== 'string' || !materials.length) continue
    const stock = formatStageStock(
      materials.map(({ id, name }) => ({ name, count: inventory[id] }))
    )
    const icons = materials.slice(0, /^PR-/.test(option.value) ? 2 : 1).map((item) => item.name)
    drops.set(option.value, { icons, stock })
  }
  return drops
})

function stageIcons(stage) {
  return stageDrops.value.get(stage)?.icons ?? []
}

function stageStock(stage) {
  return stageDrops.value.get(stage)?.stock ?? ''
}

function stageIconNodes(stage) {
  return stageIcons(stage).map((name) =>
    h('img', {
      key: name,
      class: 'weekly-stage-icon',
      src: itemIconUrl(name),
      alt: '',
      draggable: false,
      loading: 'lazy',
      onError: (event) => {
        event.target.hidden = true
      }
    })
  )
}

function stageLabels(option) {
  return splitStageInventoryLabel(option.label, stageStock(option.value))
}

function renderStageOption(option) {
  const { stageLabel, inventoryLabel } = stageLabels(option)
  return h('span', { class: 'weekly-stage-option' }, [
    h('span', { class: 'weekly-stage-icons' }, stageIconNodes(option.value)),
    h('span', { class: 'weekly-stage-text' }, [
      h('span', { class: 'weekly-stage-name' }, stageLabel),
      inventoryLabel && h('span', { class: 'weekly-stage-stock' }, inventoryLabel),
      option.efficiencyHint &&
        h('span', { class: 'weekly-stage-efficiency' }, option.efficiencyHint)
    ])
  ])
}

function renderStageTag(plan) {
  return ({ option, handleClose }) => {
    const { inventoryLabel } = stageLabels(option)
    const hint = [inventoryLabel, option.efficiencyHint].filter(Boolean).join(' · ')
    return h(
      NTag,
      {
        ...tipProps(hint || undefined),
        class: stageIcons(option.value).length ? 'weekly-stage-tag' : undefined,
        type: isToday(plan.weekday) ? 'success' : 'default',
        closable: true,
        bordered: false,
        onMousedown: (event) => {
          event.preventDefault()
          event.stopPropagation()
        },
        onContextmenu: (event) => {
          event.stopPropagation()
          openCopyDialog(plan, option.value, event)
        },
        onPointerdown: (event) => {
          if (event.pointerType === 'touch') {
            event.preventDefault()
            event.stopPropagation()
            startCopyDialogLongPress(plan, option.value)
          }
        },
        onPointerup: (event) => {
          event.stopPropagation()
          endCopyDialogLongPress(event)
        },
        onPointercancel: (event) => {
          event.stopPropagation()
          cancelCopyDialogLongPress()
        },
        onPointerleave: (event) => {
          event.stopPropagation()
          cancelCopyDialogLongPress()
        },
        onTouchstart: (event) => {
          event.preventDefault()
          event.stopPropagation()
          startCopyDialogLongPress(plan, option.value)
        },
        onTouchend: (event) => {
          event.stopPropagation()
          endCopyDialogLongPress(event)
        },
        onTouchmove: (event) => {
          event.stopPropagation()
          cancelCopyDialogLongPress()
        },
        onTouchcancel: (event) => {
          event.stopPropagation()
          cancelCopyDialogLongPress()
        },
        onClick: (event) => {
          event.preventDefault()
          event.stopPropagation()
        },
        onClose: (event) => {
          cancelCopyDialogLongPress()
          event.stopPropagation()
          handleClose()
        }
      },
      {
        default: () => [...stageIconNodes(option.value), formatStageLabel(option.value)]
      }
    )
  }
}

function isToday(weekday) {
  return WEEKDAYS[currentWeekdayIndex.value] === weekday
}

function openCopyDialog(plan, stage, event = null) {
  event?.preventDefault?.()
  cancelCopyDialogLongPress()
  copySourceWeekday.value = plan.weekday
  copyStageValue.value = stage
  copyTargetDays.value = maa_weekly_plan.value
    .filter((item) => Array.isArray(item.stage))
    .filter((item) => item.stage.includes(stage))
    .map((item) => item.weekday)
  copyDialogVisible.value = true
}

function toggleSelectAllCopyDays(checked) {
  copyTargetDays.value = checked ? [...WEEKDAYS] : []
}

function applyStageToSelectedDays() {
  for (const weekday of WEEKDAYS) {
    const plan = maa_weekly_plan.value.find((item) => item.weekday === weekday)
    if (!plan) {
      continue
    }
    if (!Array.isArray(plan.stage)) {
      plan.stage = []
    }
    const shouldInclude = copyTargetDays.value.includes(weekday)
    const alreadyIncluded = plan.stage.includes(copyStageValue.value)
    if (shouldInclude && !alreadyIncluded) {
      plan.stage = [...plan.stage, copyStageValue.value]
    } else if (!shouldInclude && alreadyIncluded) {
      plan.stage = plan.stage.filter((stage) => stage !== copyStageValue.value)
    }
  }
  closeCopyDialog()
}

function closeCopyDialog() {
  cancelCopyDialogLongPress()
  copyDialogVisible.value = false
  copyTargetDays.value = []
  copySourceWeekday.value = ''
  copyStageValue.value = ''
}

function startCopyDialogLongPress(plan, stage) {
  cancelCopyDialogLongPress()
  copyDialogLongPressTriggered = false
  copyDialogLongPressTimer = window.setTimeout(() => {
    copyDialogLongPressTriggered = true
    openCopyDialog(plan, stage)
  }, 600)
}

function endCopyDialogLongPress(event) {
  if (copyDialogLongPressTriggered) {
    event?.preventDefault?.()
    event?.stopPropagation?.()
  }
  cancelCopyDialogLongPress()
}

function cancelCopyDialogLongPress() {
  if (copyDialogLongPressTimer !== null) {
    window.clearTimeout(copyDialogLongPressTimer)
    copyDialogLongPressTimer = null
  }
  copyDialogLongPressTriggered = false
}
</script>

<template>
  <div ref="panel" class="maa-weekly">
    <!-- 所有方案共用：先选执行方式，它决定下面每天的关卡填“每次吃药”还是“体力阈值”；
         这种方式自己的设置紧跟在它下面。 -->
    <TaskFields title="执行">
      <TaskField label="执行方式" wide>
        <n-radio-group
          v-model:value="stage_plan_runner"
          class="weekly-runner"
          name="stage-plan-runner"
          aria-label="刷理智执行方式"
        >
          <n-radio v-for="option in runnerOptions" :key="option.value" :value="option.value">
            <span class="weekly-runner-label">{{ option.label }}</span>
            <span class="weekly-runner-description">{{ option.description }}</span>
          </n-radio>
        </n-radio-group>
      </TaskField>
      <template v-if="stage_plan_runner === 'maa'">
        <!-- ID 输入框一直在原位，关闭上报时只是不可编辑，开关切换时这一行不会变形。 -->
        <TaskField label="上报至企鹅物流" help="填写 ID 关联个人账号，留空则匿名上报。">
          <n-input
            v-model:value="maa_penguin_id"
            class="weekly-report-id"
            :disabled="!maa_report_to_penguin"
            placeholder="ID（可选，留空匿名）"
            aria-label="企鹅物流 ID"
          />
          <n-switch v-model:value="maa_report_to_penguin" aria-label="上报至企鹅物流" />
        </TaskField>
        <TaskField label="上报至一图流" help="填写 ID 关联个人账号，留空则匿名上报。">
          <n-input
            v-model:value="maa_yituliu_id"
            class="weekly-report-id"
            :disabled="!maa_report_to_yituliu"
            placeholder="ID（可选，留空匿名）"
            aria-label="一图流 ID"
          />
          <n-switch v-model:value="maa_report_to_yituliu" aria-label="上报至一图流" />
        </TaskField>
      </template>
      <TaskField
        v-else-if="stage_plan_runner === 'mower'"
        label="关卡体力默认值"
        help="关卡数据中没有理智消耗时，按这个值计算体力阈值。"
      >
        <mower-input-number
          v-model:value="ap_fallback"
          :min="0"
          :max="999"
          :show-button="false"
          placeholder="体力"
          :input-props="{ 'aria-label': '关卡体力默认值' }"
        >
          <template #suffix>理智</template>
        </mower-input-number>
      </TaskField>
      <DailyIntervalField />
    </TaskFields>

    <!-- 当前方案与它在活动结束后切换到的方案在同一组。 -->
    <TaskFields title="方案">
      <WeeklyPlanSelector part="plan" />
      <WeeklyPlanSelector part="fallback" />
    </TaskFields>

    <section class="weekly-week" aria-labelledby="weekly-week-title">
      <div class="weekly-week-head">
        <h4 id="weekly-week-title" class="weekly-section-title">每天的关卡</h4>
        <span class="weekly-plan-tag" v-bind="tipProps(`随方案“${planName}”保存`)">
          <span class="weekly-visually-hidden">方案</span>
          <n-icon :component="DocumentTextOutline" :size="12" aria-hidden="true" />
          {{ planName }}
        </span>
        <help-text label="周计划说明">
          <div>支持 MAA 支持的所有关卡。</div>
          <div>列表与表格编辑同一份配置；今天的日期和关卡以绿色标出。</div>
          <div>列表中可手动输入关卡；右键（或长按）关卡标签可追加到其他日期。</div>
          <div>表格中点击格子切换“打”，活动关卡跟随资源包动态加入表格。</div>
          <div>库存选关随方案分别保存，规则只作用于已选择的关卡，不会自动加入关卡。</div>
        </help-text>
        <div class="weekly-week-tools">
          <label class="weekly-plan-filter">
            <n-switch
              v-model:value="filterStageByAvailability"
              size="small"
              aria-label="只显示当日开放关卡"
            />
            只显示当日开放
          </label>
          <n-button-group size="small" class="weekly-plan-mode" aria-label="周计划视图">
            <n-button
              v-for="mode in editorModes"
              :key="mode.value"
              :type="editorMode === mode.value ? 'primary' : 'default'"
              :secondary="editorMode === mode.value"
              :data-tip="`${mode.label}视图`"
              :aria-label="`${mode.label}视图`"
              :aria-pressed="editorMode === mode.value"
              @click="editorMode = mode.value"
            >
              <template #icon><n-icon :component="mode.icon" /></template>
            </n-button>
          </n-button-group>
        </div>
      </div>

      <div class="weekly-week-card">
        <table v-if="editorMode === 'list'" class="weekly-plan-table">
          <thead>
            <tr>
              <th class="weekday-column">日期</th>
              <th>关卡</th>
              <th v-if="stage_plan_runner === 'maa'" class="number-column">每次吃药</th>
              <th v-if="stage_plan_runner === 'mower'" class="number-column">体力阈值</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="plan in maa_weekly_plan"
              :key="plan.weekday"
              :class="{ 'weekly-today': isToday(plan.weekday) }"
            >
              <td class="weekday-column">
                <span
                  class="weekday-pill"
                  :class="{ 'weekday-pill--today': isToday(plan.weekday) }"
                  v-bind="tipProps(isToday(plan.weekday) ? '今天' : undefined)"
                >
                  {{ plan.weekday }}
                </span>
              </td>
              <td class="stage-column">
                <div class="task-field-control">
                  <n-select
                    v-model:value="plan.stage"
                    size="small"
                    multiple
                    filterable
                    tag
                    :options="filteredStageOptions(plan.weekday)"
                    :render-tag="renderStageTag(plan)"
                    :render-label="renderStageOption"
                    :on-create="createTag"
                    :menu-props="{ class: 'weekly-stage-menu' }"
                    :virtual-scroll="false"
                    placeholder="选择关卡"
                    :aria-label="`${plan.weekday}的关卡`"
                  />
                </div>
              </td>
              <td v-if="stage_plan_runner === 'maa'" class="number-column">
                <span class="weekly-mobile-label">每次吃药</span>
                <mower-input-number
                  v-model:value="plan.medicine"
                  size="small"
                  :min="0"
                  :max="999"
                  :show-button="false"
                  :input-props="{ 'aria-label': `${plan.weekday}每次吃药` }"
                >
                  <template #suffix>药</template>
                </mower-input-number>
              </td>
              <td v-if="stage_plan_runner === 'mower'" class="number-column">
                <span class="weekly-mobile-label">体力阈值</span>
                <mower-input-number
                  v-model:value="plan.sanity_threshold"
                  size="small"
                  :min="0"
                  :max="210"
                  :show-button="false"
                  :input-props="{ 'aria-label': `${plan.weekday}体力阈值` }"
                >
                  <template #suffix>理智</template>
                </mower-input-number>
              </td>
            </tr>
          </tbody>
        </table>
        <MaaWeeklyTable
          v-else
          v-model:stage-order="tableStageOrder"
          :latest-activity-options="latestActivityOptions"
          :filter-stage-by-availability="filterStageByAvailability"
          :stage-icons="stageIcons"
          :stage-stock="stageStock"
          :render-stage-option="renderStageOption"
        />

        <div class="weekly-week-foot">
          <span class="activity-resource-status">
            <span v-if="activityLoading">正在读取活动关卡…</span>
            <span v-else-if="activityError" class="activity-resource-error" role="alert">{{
              activityError
            }}</span>
            <span v-else-if="!latestActivityOptions.length">
              当前资源没有活动关卡；游戏中已有活动时，请在设置中更新 Mower 资源。
            </span>
            <span v-else>已读取活动关卡。</span>
            <n-button
              size="tiny"
              text
              type="primary"
              :loading="activityLoading"
              @click="loadLatestActivityStages"
            >
              重新读取
            </n-button>
          </span>
          <a
            class="settings-link weekly-wiki-link"
            :href="prtsStages"
            target="_blank"
            rel="noopener noreferrer"
          >
            PRTS.wiki 关卡一览
            <n-icon :component="OpenOutline" :size="13" aria-hidden="true" />
          </a>
        </div>
      </div>
    </section>

    <!-- 理智药与复刻活动所有方案共用。理智药紧接每天的关卡，与每次吃药或体力阈值一起决定用药。 -->
    <TaskFields title="理智药">
      <TaskField
        label="使用临期理智药"
        :hint="
          Number(medicine_expire_days) > 0
            ? `服用剩余不足 ${medicine_expire_days} 天的理智药`
            : '填 0 不服用'
        "
      >
        <mower-input-number
          v-model:value="medicine_expire_days"
          :min="0"
          :max="999"
          :show-button="false"
          placeholder="0"
          :input-props="{ 'aria-label': '使用还剩几天过期的理智药' }"
        >
          <template #suffix>天</template>
        </mower-input-number>
      </TaskField>
      <TaskField label="用完理智药的日期" :help="medicineDateHelp">
        <n-date-picker
          v-model:formatted-value="scheduledMedicineDate"
          type="date"
          value-format="yyyy-MM-dd"
          placeholder="选择日期"
          clearable
          :input-props="{ 'aria-label': '用完理智药的日期' }"
        />
      </TaskField>
    </TaskFields>

    <TaskFields title="复刻活动">
      <TaskField
        label="优先刷复刻SS活动普通战斗关"
        inline
        help="有复刻 SS 活动时，先把每个普通战斗关各打一次，再执行周计划。"
      >
        <n-switch
          v-model:value="event_rerun.enabled"
          aria-label="优先刷复刻SS活动普通战斗关（每关一次）"
        />
      </TaskField>
      <TaskField v-if="event_rerun.enabled" label="复刻关允许使用理智药" inline>
        <n-switch v-model:value="event_rerun.use_sanity_potion" aria-label="复刻关允许使用理智药" />
      </TaskField>
      <div v-if="stage_plan_enable && event_rerun.enabled" class="task-field--wide">
        <EventRerun />
      </div>
    </TaskFields>

    <!-- 库存选关随方案保存，规则只作用于每天的关卡中已选的关卡。它的内容最长，放在最后，
         不把其他各组压到下面。 -->
    <section class="weekly-inventory" aria-labelledby="weekly-inventory-title">
      <div class="weekly-section-head">
        <h4 id="weekly-inventory-title" class="weekly-section-title">库存选关</h4>
        <span class="weekly-plan-tag" v-bind="tipProps(`随方案“${planName}”保存`)">
          <span class="weekly-visually-hidden">方案</span>
          <n-icon :component="DocumentTextOutline" :size="12" aria-hidden="true" />
          {{ planName }}
        </span>
      </div>
      <MaaStageInventory
        :game-date="gameDate"
        :stage-icons="stageIcons"
        @chip-limits-applied="applyChipStageSelection"
        @stage-options="inventoryData = $event"
      />
    </section>

    <n-modal
      v-model:show="copyDialogVisible"
      preset="card"
      title="追加到其他日期"
      :style="{ width: '320px', maxWidth: 'calc(100vw - 32px)' }"
      :mask-closable="false"
    >
      <n-space vertical :size="12">
        <div>关卡：<b>{{ formatStageLabel(copyStageValue) }}</b></div>
        <div>来源日期：<b>{{ copySourceWeekday }}</b></div>
        <n-checkbox
          :checked="copyTargetDays.length === WEEKDAYS.length"
          :indeterminate="copyTargetDays.length > 0 && copyTargetDays.length < WEEKDAYS.length"
          @update:checked="toggleSelectAllCopyDays"
        >
          全选
        </n-checkbox>
        <n-checkbox-group v-model:value="copyTargetDays">
          <n-space vertical>
            <n-checkbox v-for="weekday in WEEKDAYS" :key="weekday" :value="weekday">
              <span
                :class="{
                  'stage-unavailable': !isStageAvailableOnWeekday(copyStageValue, weekday)
                }"
              >
                {{ weekday }}
              </span>
              <span v-if="!isStageAvailableOnWeekday(copyStageValue, weekday)" class="stage-hint">
                (本日不开)</span
              >
            </n-checkbox>
          </n-space>
        </n-checkbox-group>
        <n-flex justify="end">
          <n-button @click="closeCopyDialog">取消</n-button>
          <n-button type="primary" @click="applyStageToSelectedDays">确认追加</n-button>
        </n-flex>
      </n-space>
    </n-modal>
  </div>
</template>

<style scoped lang="scss">
/* 刷理智自上而下排列各组，组与组之间留出相同的间距；标题、表面和控件尺寸与其他任务一致。 */
.maa-weekly {
  display: grid;
  gap: 28px;
  min-width: 0;
  container: weekly-plan / inline-size;
}

.maa-weekly > :deep(.task-fields + .task-fields) {
  margin-top: 0;
}

/* 随方案保存的每天的关卡和库存选关：标题旁的标签写出当前方案名；没有标签的各组所有方案共用。 */
.weekly-section-head {
  display: flex;
  align-items: center;
  gap: 8px;
  min-height: 28px;
  padding-inline: 2px;
}

.weekly-plan-tag {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  height: 20px;
  padding: 0 7px;
  border: 1px solid var(--settings-border, var(--mower-border));
  border-radius: 999px;
  color: var(--mower-text-muted);
  font-size: 11.5px;
  line-height: 18px;
  white-space: nowrap;
}

.weekly-visually-hidden {
  position: absolute;
  width: 1px;
  height: 1px;
  margin: -1px;
  padding: 0;
  overflow: hidden;
  clip-path: inset(50%);
  white-space: nowrap;
  border: 0;
}

.weekly-section-title {
  margin: 0;
  color: var(--mower-text);
  font-size: 14px;
  font-weight: 600;
  line-height: 22px;
}

.weekly-inventory {
  display: grid;
  gap: 10px;
  min-width: 0;
}

/* 每天的关卡：标题行右侧是开放日筛选和视图切换，下面是一天一行的表面。 */
.weekly-week {
  display: grid;
  gap: 10px;
  min-width: 0;
}

.weekly-week-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 10px;
  min-height: 28px;
  padding-inline: 2px;
}

.weekly-week-tools {
  display: inline-flex;
  align-items: center;
  gap: 14px;
  margin-left: auto;
}

.weekly-plan-filter {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: var(--mower-text-muted);
  font-size: 12.5px;
  cursor: pointer;
}

.weekly-week-card {
  min-width: 0;
  overflow: hidden;
  border: 1px solid var(--settings-border);
  border-radius: var(--settings-radius);
  corner-shape: var(--mower-corner-shape);
  background: var(--mower-surface);
}

/* 表格视图放在同一块表面里：工具栏成为表面的第一行，表格不再另加阴影和圆角。 */
.weekly-week-card :deep(.table-editor-toolbar) {
  margin: 0;
  padding: 10px 16px;
  border-bottom: 1px solid var(--settings-border);
}

.weekly-week-card :deep(.task-table-wrap) {
  border-radius: 0;
  box-shadow: none;
}

.weekly-plan-table {
  width: 100%;
  border-collapse: collapse;

  th {
    padding: 9px 8px 7px;
    color: var(--mower-text-muted);
    font-size: 12px;
    font-weight: 500;
    text-align: left;
  }

  td {
    padding: 6px 8px;
    border-top: 1px solid var(--settings-border);
    vertical-align: middle;
  }

  :is(th, td):first-child {
    padding-left: 16px;
  }

  :is(th, td):last-child {
    padding-right: 16px;
  }

  /* 表头文字与下方内容对齐：日期一列居中，表头、今天的标签和其他日期在同一条中线上；
     关卡和每次吃药的内容在框内缩进 12px，表头文字也缩进 12px。 */
  .weekday-column {
    text-align: center;
  }

  th:not(.weekday-column) {
    text-indent: 12px;
  }

  /* 今天所在的一行：浅绿色底。 */
  tr.weekly-today td {
    background: color-mix(in srgb, var(--mower-primary) 6%, transparent);
  }
}

.weekday-column {
  width: 72px;
  white-space: nowrap;
}

.number-column {
  width: 96px;
}

/* 日期标签和同一行的选择框、输入框用同样的圆角，高度接近，圆角才显得一致。
   今天的标签描绿边、写绿字，和今天的关卡标签同色，一眼能看出今天刷什么。 */
.weekday-pill {
  display: inline-flex;
  box-sizing: border-box;
  align-items: center;
  justify-content: center;
  min-width: 48px;
  padding: 4px 10px;
  border: 1px solid transparent;
  border-radius: calc(8px * var(--mower-corner-scale));
  corner-shape: var(--mower-corner-shape);
  line-height: 22px;
}

.weekday-pill--today {
  border-color: var(--mower-primary);
  background: var(--mower-surface);
  color: var(--mower-primary-text, var(--mower-primary));
  font-weight: 600;
}

.weekly-mobile-label {
  display: none;
}

/* 表面底部：活动关卡的读取状态和关卡一览。 */
.weekly-week-foot {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 4px 12px;
  padding: 9px 16px;
  border-top: 1px solid var(--settings-border);
}

.activity-resource-status {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px 10px;
  color: var(--mower-text-muted);
  font-size: 12.5px;
  line-height: 1.6;
}

.activity-resource-error {
  color: var(--mower-error);
}

.weekly-wiki-link {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 12.5px;
  white-space: nowrap;
}

@container weekly-plan (max-width: 520px) {
  .weekly-plan-table {
    display: block;

    thead {
      display: none;
    }

    tbody {
      display: grid;
    }

    tr {
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 8px 12px;
      padding: 12px 14px;
    }

    tr + tr {
      border-top: 1px solid var(--settings-border);
    }

    tr.weekly-today {
      background: color-mix(in srgb, var(--mower-primary) 6%, transparent);
    }

    td,
    :is(th, td):first-child,
    :is(th, td):last-child {
      width: auto;
      min-width: 0;
      height: auto;
      padding: 0;
      border-top: 0;
      background: none;
    }

    .weekday-column,
    .stage-column {
      grid-column: 1 / -1;
    }

    .weekday-column {
      text-align: start;
    }

    .number-column {
      display: grid;
      gap: 6px;
    }

    .weekly-mobile-label {
      display: block;
      color: var(--mower-text-muted);
      font-size: 12px;
    }
  }

  .weekly-week-tools {
    flex-basis: 100%;
    justify-content: space-between;
    margin-left: 0;
  }
}

.weekly-runner {
  display: grid;
  gap: 8px;
}

.weekly-runner-label {
  font-weight: 600;
}

.weekly-runner-description {
  margin-left: 8px;
  color: var(--mower-text-muted);
  font-size: 12.5px;
}

.weekly-report-id {
  flex: none;
  width: 200px;
  max-width: 100%;
}

.stage-unavailable {
  opacity: 0.45;
}

.stage-hint {
  font-size: 0.8em;
  opacity: 0.6;
  margin-left: 2px;
}
</style>

<style>
/* 关卡标签、下拉选项和今日执行预览中的材料图标：放大到接近标签的高度，排在最左侧领起关卡名；
   芯片关的两种芯片叠放。标签与选项由 n-select 绘制，不在本组件的样式作用域内；
   表格视图和库存选关也用这些类名。 */
.weekly-stage-icon {
  flex: none;
  width: 20px;
  height: 20px;
  margin-right: 4px;
  object-fit: contain;
  vertical-align: -5px;
}

.weekly-stage-icon + .weekly-stage-icon {
  margin-left: -8px;
}

/* 横屏时菜单在选择框上方或下方都要能完整展开。 */
.weekly-stage-menu.n-base-select-menu .n-scrollbar {
  max-height: min(var(--n-height), calc(50dvh / var(--mower-zoom, 1) - 32px));
}

.weekly-stage-menu .n-base-select-option .n-base-select-option__content {
  flex: 1;
  white-space: normal;
  overflow-wrap: anywhere;
}

/* 单图标、双芯片和无图标的选项共用一列，库存从关卡名下方开始。 */
.weekly-stage-option {
  display: grid;
  grid-template-columns: 34px minmax(0, 1fr);
  align-items: center;
  column-gap: 6px;
  padding-block: 5px;
  line-height: 20px;
}

.weekly-stage-icons {
  display: flex;
  justify-content: center;
}

.weekly-stage-icons .weekly-stage-icon {
  margin-right: 0;
}

.weekly-stage-icons .weekly-stage-icon + .weekly-stage-icon {
  margin-left: -6px;
}

.weekly-stage-text {
  display: flex;
  flex-wrap: wrap;
  column-gap: 12px;
}

.weekly-stage-name {
  flex-basis: 100%;
}

.weekly-stage-stock,
.weekly-stage-efficiency {
  color: var(--mower-supporting-ink);
  font-size: 12.5px;
  font-variant-numeric: tabular-nums;
  word-break: keep-all;
}

.weekly-stage-efficiency {
  margin-left: auto;
}

/* 带图标的关卡标签：左侧内边距收窄，图标贴近标签左端。 */
.weekly-stage-tag.n-tag {
  padding-left: 3px;
}

.weekly-stage-tag .n-tag__content {
  display: inline-flex;
  align-items: center;
}
</style>
