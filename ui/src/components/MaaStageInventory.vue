<script setup>
import { tipProps } from '@/utils/hoverTips'
import axios from 'axios'
import { storeToRefs } from 'pinia'
import { useMessage } from 'naive-ui'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import AddOutline from '@vicons/ionicons5/es/AddOutline'
import CloseOutline from '@vicons/ionicons5/es/CloseOutline'
import TrashOutline from '@vicons/ionicons5/es/TrashOutline'
import { useConfigStore } from '@/stores/config'
import { useResourceVersionStore } from '@/stores/resourceVersion'
import {
  applyChipLimitPreset,
  createInventoryItemOption,
  createLimitRule,
  createRatioMember,
  evaluateLimitRule,
  inventoryCount,
  previewInventorySelection,
  selectRatioMember
} from '@/utils/maa_stage_inventory'
import { WEEKDAYS, getGameWeekdayIndex } from '@/utils/maa_weekly_plan'
import SettingsNote from '@/configuration/kit/SettingsNote.vue'
import TaskField from '@/configuration/kit/TaskField.vue'
import TaskFields from '@/configuration/kit/TaskFields.vue'
import { renderItemLabel } from '@/utils/item_select'
import { itemIconUrl } from '@/utils/itemIconUrl'

const message = useMessage()
// 每天的关卡与库存选关共用同一次读取的掉落和库存。
// stageIcons 由每天的关卡传回，今日执行预览的关卡标签用同样的图标。
const props = defineProps({ stageIcons: { type: Function, default: () => [] }, gameDate: String })
const emit = defineEmits(['chip-limits-applied', 'stage-options'])
const store = useConfigStore()
const resourceVersion = useResourceVersionStore()
const {
  maa_stage_inventory_enable,
  maa_stage_limit_rules,
  maa_stage_ratio_rules,
  maa_weekly_plan,
  maa_weekly_plan_active
} = storeToRefs(store)

const loading = ref(false)
const refreshing = ref(false)
const loadError = ref('')
const stageOptions = ref([])
const itemOptions = ref([])
const inventory = ref({})
const inventoryUpdatedAt = ref('')
const activitySuggestions = ref([])
const selectedActivity = ref(null)
const activityOptions = computed(() =>
  activitySuggestions.value.map(({ name, preloaded }) => ({
    value: name,
    label: preloaded ? `${name}（预载）` : name
  }))
)
const activityRatioSuggestion = computed(() =>
  activitySuggestions.value.find((entry) => entry.name === selectedActivity.value)
)
const limitStageToAdd = ref(null)
const activePlanLabel = computed(() => maa_weekly_plan_active.value || '当前方案')

const currentWeekdayIndex = computed(() =>
  getGameWeekdayIndex(props.gameDate ? new Date(props.gameDate) : undefined)
)

const currentWeekday = computed(() => WEEKDAYS[currentWeekdayIndex.value])
const currentPlanStages = computed(() => {
  const plan = maa_weekly_plan.value.find((item) => item.weekday === currentWeekday.value)
  return Array.isArray(plan?.stage) ? plan.stage : []
})

const stageOptionMap = computed(
  () => new Map(stageOptions.value.map((option) => [option.value, option]))
)
const itemOptionMap = computed(
  () => new Map(itemOptions.value.map((option) => [option.value, option]))
)
const itemAliasMap = computed(() => {
  const aliases = new Map()
  for (const option of itemOptions.value) {
    const itemId = String(option?.id || option?.value || '').trim()
    if (!itemId) {
      continue
    }
    for (const alias of [option.value, option.id, option.name, option.label]) {
      const normalized = String(alias || '').trim()
      if (normalized) {
        aliases.set(normalized, itemId)
      }
    }
  }
  return aliases
})

const selectedStageValues = computed(() => {
  const selected = new Set()
  for (const plan of maa_weekly_plan.value) {
    for (const stage of Array.isArray(plan?.stage) ? plan.stage : []) {
      if (stage && stage !== 'Annihilation') {
        selected.add(stage)
      }
    }
  }
  return selected
})

const selectedStageOptions = computed(() =>
  stageOptions.value.filter((option) => selectedStageValues.value.has(option.value))
)

const limitStageOptions = computed(() => {
  const bound = new Set(maa_stage_limit_rules.value.map((rule) => rule.stage))
  return selectedStageOptions.value.map((option) => ({
    ...option,
    disabled: bound.has(option.value)
  }))
})

const previewResult = computed(() => {
  if (!maa_stage_inventory_enable.value) {
    return { stages: [...currentPlanStages.value], limitSkipped: [], ratioDecisions: [] }
  }
  return previewInventorySelection(
    currentPlanStages.value,
    maa_stage_limit_rules.value,
    maa_stage_ratio_rules.value,
    inventory.value,
    itemAliasMap.value
  )
})

function stageLabel(stage) {
  return stageOptionMap.value.get(stage)?.label || stage || '未选择关卡'
}

function withCurrentOption(options, value, label = value) {
  if (!value || options.some((option) => option.value === value)) {
    return options
  }
  return [{ value, label }, ...options]
}

function stageOptionsFor(value) {
  return withCurrentOption(selectedStageOptions.value, value)
}

// 物品下拉的取值：旧配置或活动关卡中数字形式的物品编号按字符串比较。
function itemValue(item) {
  return item?.item_id ? String(item.item_id) : null
}

// 有两种以上物品时，怎样判断这条规则达到上限。
const operatorOptions = [
  { value: 'and', label: '全部达到才跳过' },
  { value: 'or', label: '任一达到就跳过' }
]

function itemOptionsFor(item) {
  const value = String(item?.item_id || '')
  return withCurrentOption(itemOptions.value, value, item?.item_name || value)
}

function ratioStageOptions(rule, memberIndex) {
  const used = new Set(
    (rule.members || [])
      .filter((_, index) => index !== memberIndex)
      .map((member) => member.stage)
      .filter(Boolean)
  )
  return stageOptionsFor(rule.members?.[memberIndex]?.stage).map((option) => ({
    ...option,
    disabled: used.has(option.value)
  }))
}

function limitEvaluation(rule) {
  return evaluateLimitRule(rule, inventory.value, itemAliasMap.value)
}

function displayInventoryCount(item) {
  return inventoryCount(item, inventory.value, itemAliasMap.value)
}

function memberScore(member) {
  const ratio = Number(member?.ratio) || 0
  if (ratio <= 0 || !(member?.item_id || member?.item_name)) {
    return null
  }
  return displayInventoryCount(member) / ratio
}

function selectedRatioMember(rule) {
  if (previewResult.value.limitFallback) return null
  const excludedStages = new Set(
    (rule.members || [])
      .map((member) => member.stage)
      .filter((stage) => stage && !selectedStageValues.value.has(stage))
  )
  return (
    selectRatioMember(
      rule,
      inventory.value,
      excludedStages,
      currentPlanStages.value,
      itemAliasMap.value
    )?.member || null
  )
}

let inventoryRequest = 0
onBeforeUnmount(() => {
  inventoryRequest += 1
})

async function loadInventoryRuleData() {
  const request = ++inventoryRequest
  loading.value = true
  loadError.value = ''
  try {
    const response = await axios.get(`${import.meta.env.VITE_HTTP_URL}/stage/inventory-rules`)
    if (request !== inventoryRequest) return
    stageOptions.value = Array.isArray(response.data.stages) ? response.data.stages : []
    itemOptions.value = Array.isArray(response.data.items) ? response.data.items : []
    inventory.value = response.data.inventory || {}
    inventoryUpdatedAt.value = response.data.inventory_updated_at || ''
    const { activity_ratio_suggestions: suggestions, activity_ratio_suggestion: legacy } =
      response.data
    activitySuggestions.value = Array.isArray(suggestions) ? suggestions : legacy ? [legacy] : []
    if (!activityRatioSuggestion.value) {
      selectedActivity.value = activitySuggestions.value[0]?.name ?? null
    }
    emit('stage-options', { stages: stageOptions.value, inventory: inventory.value })
  } catch (error) {
    if (request !== inventoryRequest) return
    loadError.value = error?.response?.data?.message || error.message || '读取库存选关数据失败'
  } finally {
    if (request === inventoryRequest) loading.value = false
  }
}

async function refreshInventory() {
  refreshing.value = true
  try {
    const response = await axios.get(`${import.meta.env.VITE_HTTP_URL}/cultivate-fetch`)
    if (!response.data?.success) {
      throw new Error(response.data?.message || '库存刷新失败')
    }
    await loadInventoryRuleData()
    message.success('库存已刷新')
  } catch (error) {
    message.error(error?.response?.data?.message || error.message || '库存刷新失败')
  } finally {
    refreshing.value = false
  }
}

// 在列表末尾选中关卡即添加这条规则，不需要再点按钮。
function addLimitRule(stage = limitStageToAdd.value) {
  const stageOption = stageOptionMap.value.get(stage)
  limitStageToAdd.value = null
  if (!stageOption) {
    return
  }
  maa_stage_limit_rules.value.push(createLimitRule(stageOption))
}

function applyChipLimits() {
  maa_stage_limit_rules.value = applyChipLimitPreset(
    maa_stage_limit_rules.value,
    stageOptions.value
  )
  maa_stage_inventory_enable.value = true
  emit('chip-limits-applied')
  message.success('已启用库存选关、绑定芯片上限、勾选芯片关卡，并将排序提升到剿灭之后')
}

function removeLimitRule(index) {
  maa_stage_limit_rules.value.splice(index, 1)
}

function changeLimitRuleStage(rule, stage) {
  const stageOption = stageOptionMap.value.get(stage)
  rule.stage = stage
  rule.items = (stageOption?.materials || []).map((item) => ({
    item_id: String(item.id ?? ''),
    item_name: item.name,
    limit: 0
  }))
}

function addLimitItem(rule) {
  rule.items.push({ item_id: '', item_name: '', limit: 0 })
}

function updateItem(item, value) {
  const normalized = String(value || '').trim()
  const option = itemOptionMap.value.get(normalized)
  item.item_id = normalized
  item.item_name = option?.label || normalized
}

function addRatioRule() {
  maa_stage_ratio_rules.value.push({
    name: `比例规则 ${maa_stage_ratio_rules.value.length + 1}`,
    enabled: true,
    members: [createRatioMember(), createRatioMember()]
  })
}

function removeRatioRule(index) {
  maa_stage_ratio_rules.value.splice(index, 1)
}

function addRatioMember(rule) {
  rule.members.push(createRatioMember())
}

function changeRatioStage(member, stage) {
  const stageOption = stageOptionMap.value.get(stage)
  const defaultItem = stageOption?.materials?.[0]
  member.stage = stage
  // 活动关卡的掉落物编号是数字，统一成字符串，物品下拉才能找到这一项并画出图标。
  member.item_id = String(defaultItem?.id ?? '')
  member.item_name = defaultItem?.name || ''
  member.ratio = 0
}

function applyActivityRatioSuggestion() {
  const selected = activityRatioSuggestion.value
  if (loading.value || loadError.value || !selected) {
    return
  }
  const suggestion = {
    name: selected.name,
    enabled: selected.enabled !== false,
    activity_binding: true,
    members: (selected.members || []).map((member) => ({ ...member }))
  }
  const existingNames = new Set(maa_stage_ratio_rules.value.map((rule) => rule.name))
  let name = suggestion.name || '当前活动绑定'
  let suffix = 2
  while (existingNames.has(name)) {
    name = `${suggestion.name || '当前活动绑定'} ${suffix}`
    suffix += 1
  }
  suggestion.name = name
  maa_stage_ratio_rules.value.push(suggestion)
  message.success(`已添加「${name}」的关卡与掉落物绑定`)
}

watch(
  [maa_weekly_plan_active, () => props.gameDate, () => resourceVersion.info.current_version],
  loadInventoryRuleData,
  {
    immediate: true
  }
)
</script>

<template>
  <section class="inventory-panel">
    <SettingsNote v-if="loadError" type="error" class="inventory-error">
      {{ loadError }}
      <template #action>
        <n-button text type="primary" @click="loadInventoryRuleData">重新读取</n-button>
      </template>
    </SettingsNote>

    <n-spin :show="loading">
      <TaskFields>
        <TaskField
          label="启用库存选关"
          inline
          :hint="
            maa_stage_inventory_enable
              ? `按库存跳过或选择方案“${activePlanLabel}”中已选的关卡`
              : '未启用：物品上限和比例规则均不生效，按原计划执行'
          "
        >
          <n-switch v-model:value="maa_stage_inventory_enable" aria-label="启用库存选关" />
          <template #help>
            <ul class="inventory-rules">
              <li>只对当前方案中已选的关卡生效，切换方案时同步切换；物品上限优先于比例。</li>
              <li>使用本地库存选关，MAA 掉落回调自动更新库存。</li>
              <li>
                剿灭和上次作战不参与绑定。剿灭优先，有效上限或比例绑定关卡仍需刷取时，只执行剿灭和这些关卡。
              </li>
              <li>已选库存关卡全部达到上限后，才执行无有效库存规则的后备关卡（含上次作战）。</li>
              <li>MAA 保持自动连战，整组结算达标后停止该关；数量可能超过上限一组的掉落量。</li>
              <li>上限填 0 表示该物品不限上限；比例填 0 表示该关卡不参与比例关系计算。</li>
              <li>选关后没有剩余关卡时，本轮忽略库存上限和比例，按原计划顺序刷取。</li>
            </ul>
          </template>
        </TaskField>
        <TaskField
          label="库存"
          :hint="inventoryUpdatedAt ? `更新于 ${inventoryUpdatedAt}` : 'MAA 掉落回调会自动更新库存'"
        >
          <n-button :loading="refreshing" @click="refreshInventory">刷新库存</n-button>
        </TaskField>
      </TaskFields>
      <SettingsNote v-if="selectedStageValues.size === 0" type="info" class="top-gap">
        请先在方案“{{ activePlanLabel }}”的列表计划或表格计划中选择关卡，再配置库存上限或比例。
      </SettingsNote>

      <section class="inventory-section" aria-labelledby="inventory-limit-title">
        <div class="inventory-section-head">
          <h4 id="inventory-limit-title" class="inventory-section-title">物品上限</h4>
          <help-text label="物品上限说明">
            只列出周计划中已选的关卡；绑定后自动载入常规掉落，也可以添加自定义物品。
          </help-text>
          <span class="inventory-section-spacer" />
          <n-button
            text
            type="primary"
            :disabled="loading || !!loadError || stageOptions.length === 0"
            @click="applyChipLimits"
          >
            一键芯片上限
          </n-button>
          <help-text label="一键芯片上限说明">
            绑定全部 8 个芯片关卡：小芯片上限 5、芯片组上限 8，两种都达到才跳过。
            同时启用当前方案的库存选关，覆盖已有芯片上限，仅对当前方案已选关卡生效。
            同时勾选全部芯片关卡：开启开放日过滤时仅勾选开放日，关闭时每天勾选。
            将全部芯片关卡排在剿灭之后，保留原有其他关卡勾选；之后所有关卡均可自由拖动排序。
          </help-text>
        </div>

        <p v-if="maa_stage_limit_rules.length === 0" class="inventory-empty">
          方案“{{ activePlanLabel }}”尚未设置物品上限。
        </p>

        <!-- 每条规则只有一层表面：标题行是开关、关卡和状态，下面一行一种物品，写明库存和上限。 -->
        <div
          v-for="(rule, ruleIndex) in maa_stage_limit_rules"
          :key="`${rule.stage}-${ruleIndex}`"
          class="rule-card"
        >
          <div class="rule-head">
            <n-switch
              v-model:value="rule.enabled"
              size="small"
              :aria-label="`启用${rule.stage}的物品上限`"
            />
            <n-select
              :value="rule.stage"
              class="rule-stage"
              :bordered="false"
              filterable
              :consistent-menu-width="false"
              :options="stageOptionsFor(rule.stage)"
              aria-label="关卡"
              @update:value="(value) => changeLimitRuleStage(rule, value)"
            />
            <span
              v-if="!selectedStageValues.has(rule.stage)"
              class="rule-status rule-status--warning"
            >
              周计划未选择，不会刷取
            </span>
            <span v-else-if="rule.enabled === false" class="rule-status">规则未启用</span>
            <span
              v-else-if="maa_stage_inventory_enable && limitEvaluation(rule).active"
              class="rule-status"
              :class="limitEvaluation(rule).reached ? 'rule-status--error' : 'rule-status--success'"
            >
              {{
                !limitEvaluation(rule).reached
                  ? '未达上限'
                  : previewResult.limitFallback
                    ? '已达上限'
                    : '已达上限，将跳过'
              }}
            </span>
            <span v-else-if="maa_stage_inventory_enable" class="rule-status"> 未设置有效上限 </span>
            <n-button
              quaternary
              circle
              size="small"
              class="rule-remove"
              :aria-label="`删除${rule.stage}的物品上限`"
              data-tip="删除这条规则"
              @click="removeLimitRule(ruleIndex)"
            >
              <template #icon><n-icon :component="TrashOutline" /></template>
            </n-button>
          </div>

          <div
            v-for="(item, itemIndex) in rule.items"
            :key="`${ruleIndex}-${itemIndex}`"
            class="rule-row rule-row--limit"
          >
            <n-select
              :value="itemValue(item)"
              class="rule-item"
              filterable
              tag
              clearable
              :clear-created-options-on-clear="false"
              placeholder="选择或输入物品"
              :options="itemOptionsFor(item)"
              :render-label="renderItemLabel"
              :on-create="createInventoryItemOption"
              aria-label="物品"
              @update:value="(value) => updateItem(item, value)"
            />
            <span class="rule-count">
              库存 <b class="inventory-number">{{ displayInventoryCount(item) }}</b>
            </span>
            <label class="rule-number">
              <span>上限</span>
              <mower-input-number
                v-model:value="item.limit"
                size="small"
                :min="0"
                :precision="0"
                placeholder="0"
                :input-props="{ 'aria-label': '数量上限' }"
              />
            </label>
            <n-button
              quaternary
              circle
              size="small"
              class="rule-remove"
              aria-label="删除物品"
              data-tip="删除这种物品"
              @click="rule.items.splice(itemIndex, 1)"
            >
              <template #icon><n-icon :component="CloseOutline" /></template>
            </n-button>
          </div>
          <div class="rule-foot">
            <n-button text size="small" @click="addLimitItem(rule)">
              <template #icon><n-icon :component="AddOutline" /></template>
              添加物品
            </n-button>
            <!-- 只有两种以上物品时才需要说明怎样判断达到上限。 -->
            <n-select
              v-if="rule.items.length > 1"
              :value="rule.operator || 'and'"
              class="rule-operator"
              size="small"
              :options="operatorOptions"
              :consistent-menu-width="false"
              aria-label="多物品规则"
              @update:value="(value) => (rule.operator = value)"
            />
          </div>
        </div>

        <n-select
          :value="limitStageToAdd"
          class="rule-add"
          filterable
          :consistent-menu-width="false"
          :placeholder="selectedStageValues.size ? '添加关卡上限' : '请先在周计划中选择关卡'"
          :options="limitStageOptions"
          :disabled="!selectedStageValues.size"
          aria-label="添加关卡上限"
          @update:value="addLimitRule"
        />
      </section>

      <section class="inventory-section" aria-labelledby="inventory-ratio-title">
        <div class="inventory-section-head">
          <h4 id="inventory-ratio-title" class="inventory-section-title">关卡比例</h4>
          <help-text label="关卡比例说明">
            “库存 ÷ 比例”最小的关卡优先刷取；比例填 0
            的关卡不参与，至少两个关卡参与时规则才生效。关卡仍需在周计划中选中才会刷取。
          </help-text>
          <span class="inventory-section-spacer" />
          <div class="activity-binding">
            <n-select
              v-if="activityOptions.length > 1"
              v-model:value="selectedActivity"
              class="activity-select"
              size="small"
              aria-label="选择绑定活动"
              :options="activityOptions"
              :consistent-menu-width="false"
              :disabled="loading || !!loadError"
            />
            <span v-else-if="activityRatioSuggestion?.preloaded" class="rule-status">
              {{ activityOptions[0].label }}
            </span>
            <n-button
              text
              type="primary"
              :disabled="loading || !!loadError || !activityRatioSuggestion"
              @click="applyActivityRatioSuggestion"
            >
              一键绑定活动关卡
            </n-button>
            <help-text label="一键绑定活动关卡说明">
              为所选活动新建一条比例规则，初始比例为
              0。关卡需在周计划中选中，活动开放后才能刷取。自动切换方案时，若原方案移除了这条规则中的过期关卡，整条规则会一并删除。
            </help-text>
          </div>
        </div>

        <p v-if="maa_stage_ratio_rules.length === 0" class="inventory-empty">
          方案“{{ activePlanLabel }}”尚未设置关卡比例。
        </p>

        <div
          v-for="(rule, ruleIndex) in maa_stage_ratio_rules"
          :key="`ratio-${ruleIndex}`"
          class="rule-card"
        >
          <div class="rule-head">
            <n-switch
              v-model:value="rule.enabled"
              size="small"
              :aria-label="`启用${rule.name || '比例规则'}`"
            />
            <n-input
              v-model:value="rule.name"
              class="rule-name"
              :bordered="false"
              placeholder="比例规则名称"
              :input-props="{ 'aria-label': '比例规则名称' }"
            />
            <span v-if="rule.activity_binding" class="rule-status">随过期关卡清理</span>
            <span v-if="rule.enabled === false" class="rule-status">规则未启用</span>
            <span
              v-else-if="maa_stage_inventory_enable && selectedRatioMember(rule)"
              class="rule-status rule-status--info"
            >
              当前优先 {{ selectedRatioMember(rule).stage }}
            </span>
            <span
              v-if="
                (rule.members || []).some(
                  (member) => member.stage && !selectedStageValues.has(member.stage)
                )
              "
              class="rule-status rule-status--warning"
            >
              含周计划未选择的关卡
            </span>
            <n-button
              quaternary
              circle
              size="small"
              class="rule-remove"
              :aria-label="`删除${rule.name || '比例规则'}`"
              data-tip="删除这条规则"
              @click="removeRatioRule(ruleIndex)"
            >
              <template #icon><n-icon :component="TrashOutline" /></template>
            </n-button>
          </div>

          <div
            v-for="(member, memberIndex) in rule.members"
            :key="`${ruleIndex}-${memberIndex}`"
            class="rule-row rule-row--ratio"
          >
            <n-select
              :value="member.stage || null"
              class="rule-member-stage"
              filterable
              clearable
              placeholder="选择关卡"
              :consistent-menu-width="false"
              :options="ratioStageOptions(rule, memberIndex)"
              aria-label="关卡"
              @update:value="(value) => changeRatioStage(member, value)"
            />
            <n-select
              :value="itemValue(member)"
              class="rule-item"
              filterable
              tag
              clearable
              :clear-created-options-on-clear="false"
              placeholder="对应物品"
              :options="itemOptionsFor(member)"
              :render-label="renderItemLabel"
              :on-create="createInventoryItemOption"
              aria-label="对应物品"
              @update:value="(value) => updateItem(member, value)"
            />
            <span class="rule-count">
              库存 <b class="inventory-number">{{ displayInventoryCount(member) }}</b>
            </span>
            <label class="rule-number">
              <span>比例</span>
              <mower-input-number
                v-model:value="member.ratio"
                size="small"
                :min="0"
                placeholder="0"
                :input-props="{ 'aria-label': '比例' }"
              />
            </label>
            <span
              class="rule-score"
              v-bind="
                tipProps(
                  memberScore(member) === null ? '比例为 0 或没有物品时不参与' : '库存 ÷ 比例'
                )
              "
            >
              {{ memberScore(member) === null ? '不参与' : `÷ ${memberScore(member).toFixed(2)}` }}
            </span>
            <n-button
              quaternary
              circle
              size="small"
              class="rule-remove"
              aria-label="删除比例成员"
              data-tip="删除这个关卡"
              @click="rule.members.splice(memberIndex, 1)"
            >
              <template #icon><n-icon :component="CloseOutline" /></template>
            </n-button>
          </div>
          <div class="rule-foot">
            <n-button text size="small" @click="addRatioMember(rule)">
              <template #icon><n-icon :component="AddOutline" /></template>
              添加关卡
            </n-button>
          </div>
        </div>

        <n-button text type="primary" class="rule-add-text" @click="addRatioRule">
          <template #icon><n-icon :component="AddOutline" /></template>
          新建比例规则
        </n-button>
      </section>

      <div class="settings-group-surface top-gap preview-card">
        <div class="preview-card-head">
          <span class="preview-card-title">今日执行预览</span>
          <n-tag :type="maa_stage_inventory_enable ? 'success' : 'default'" :bordered="false">
            {{ maa_stage_inventory_enable ? '库存选关已启用' : '库存选关未启用' }}
          </n-tag>
        </div>
        <div class="settings-block">
          <p v-if="currentPlanStages.length === 0" class="inventory-empty">
            {{ currentWeekday }}未设置刷理智关卡。
          </p>
          <n-space v-else vertical :size="10">
            <div class="preview-line">
              <n-text depth="3">原计划</n-text>
              <n-space :size="6" wrap>
                <n-tag
                  v-for="(stage, index) in currentPlanStages"
                  :key="`${stage}-${index}`"
                  :class="{ 'weekly-stage-tag': stageIcons(stage).length }"
                >
                  <img
                    v-for="name in stageIcons(stage)"
                    :key="name"
                    class="weekly-stage-icon"
                    :src="itemIconUrl(name)"
                    alt=""
                    draggable="false"
                    loading="lazy"
                  />{{ stageLabel(stage) }}
                </n-tag>
              </n-space>
            </div>
            <n-alert v-if="previewResult.limitFallback" type="info" :closable="false">
              所有关卡均已达到库存上限，本轮按原计划顺序刷取。
            </n-alert>
            <div v-else-if="previewResult.limitSkipped.length" class="preview-line">
              <n-text depth="3">达到上限</n-text>
              <n-space :size="6" wrap>
                <n-tag
                  v-for="stage in previewResult.limitSkipped"
                  :key="stage"
                  type="error"
                  :class="{ 'weekly-stage-tag': stageIcons(stage).length }"
                >
                  <img
                    v-for="name in stageIcons(stage)"
                    :key="name"
                    class="weekly-stage-icon"
                    :src="itemIconUrl(name)"
                    alt=""
                    draggable="false"
                    loading="lazy"
                  />{{ stageLabel(stage) }}
                </n-tag>
              </n-space>
            </div>
            <div v-if="previewResult.ratioDecisions.length" class="preview-line">
              <n-text depth="3">比例选择</n-text>
              <n-space :size="6" wrap>
                <n-tag
                  v-for="(decision, index) in previewResult.ratioDecisions"
                  :key="`${decision.name}-${index}`"
                  type="info"
                >
                  {{ decision.name || `规则 ${index + 1}` }} → {{ decision.selected }}
                </n-tag>
              </n-space>
            </div>
            <div class="preview-line">
              <n-text depth="3">实际执行</n-text>
              <n-space :size="6" wrap>
                <n-tag
                  v-for="(stage, index) in previewResult.stages"
                  :key="`selected-${stage}-${index}`"
                  type="success"
                  :class="{ 'weekly-stage-tag': stageIcons(stage).length }"
                >
                  <img
                    v-for="name in stageIcons(stage)"
                    :key="name"
                    class="weekly-stage-icon"
                    :src="itemIconUrl(name)"
                    alt=""
                    draggable="false"
                    loading="lazy"
                  />{{ stageLabel(stage) }}
                </n-tag>
              </n-space>
            </div>
          </n-space>
        </div>
      </div>
    </n-spin>
  </section>
</template>

<style scoped lang="scss">
.inventory-panel {
  width: 100%;
  min-width: 0;
}

.top-gap {
  margin-top: 14px;
}

.inventory-error {
  margin-bottom: 12px;
}

/* 物品上限和关卡比例上下排列，各有标题；没有规则时只写一行说明。 */
.inventory-section {
  margin-top: 22px;
}

.inventory-section-title {
  margin: 0 2px 8px;
  color: var(--mower-text-muted);
  font-size: 13px;
  font-weight: 600;
  line-height: 20px;
}

.inventory-empty {
  margin: 12px 0 0;
  padding: 14px 16px;
  border: 1px dashed var(--settings-border, var(--mower-border));
  border-radius: var(--settings-radius, 12px);
  corner-shape: var(--mower-corner-shape);
  color: var(--mower-text-muted);
  font-size: 13px;
}

.inventory-rules {
  margin: 0;
  padding-inline-start: 18px;
}

/* 每个部分的标题行：标题和说明在左，一键操作在右。 */
.inventory-section-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px 6px;
  margin: 0 2px 8px;
}

.inventory-section-head .inventory-section-title {
  margin: 0;
}

.inventory-section-spacer {
  flex: 1 1 auto;
}

.activity-binding {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  max-width: 100%;
}

.activity-select {
  width: auto;
  min-width: 9rem;
  max-width: min(18rem, 100%);
}

/* 一条规则只有一层表面：标题行，下面一行一种物品或一个关卡，行间以细线分隔。 */
.rule-card {
  margin-top: 10px;
  padding: 4px var(--settings-row-inline, 16px) 8px;
  border: 1px solid var(--settings-border, var(--mower-border));
  border-radius: var(--settings-radius, 12px);
  corner-shape: var(--mower-corner-shape);
  background: var(--mower-surface);
}

.rule-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px 10px;
  min-height: 44px;
}

.rule-stage {
  flex: 0 1 auto;
  width: auto;
  min-width: 9rem;
  max-width: min(26rem, 100%);
  font-weight: 600;
}

.rule-name {
  flex: 0 1 16rem;
  min-width: 8rem;
  font-weight: 600;
}

.rule-status {
  color: var(--mower-text-muted);
  font-size: 12.5px;
  white-space: nowrap;
}

.rule-status--warning {
  color: var(--mower-warning-text, var(--mower-warning));
}

.rule-status--error {
  color: var(--mower-error);
}

.rule-status--success {
  color: var(--mower-success-text, var(--mower-primary));
}

.rule-status--info {
  color: var(--mower-primary-text, var(--mower-primary));
}

.rule-remove {
  flex: none;
  margin-left: auto;
  color: var(--mower-text-muted);
}

.rule-row {
  display: grid;
  align-items: center;
  gap: 8px 12px;
  min-width: 0;
  min-height: 48px;
  padding: 6px 0;
  border-top: 1px solid var(--settings-border, rgba(128, 128, 128, 0.14));
}

.rule-row > * {
  min-width: 0;
}

.rule-row--limit {
  grid-template-columns: minmax(10rem, 1fr) 6.5rem 9rem 28px;
}

.rule-row--ratio {
  grid-template-columns: minmax(8rem, 1fr) minmax(9rem, 1fr) 6.5rem 8rem 4.5rem 28px;
}

.rule-row .rule-remove {
  margin-left: 0;
}

.rule-count,
.rule-score {
  color: var(--mower-text-muted);
  font-size: 12.5px;
  white-space: nowrap;
}

.rule-score {
  font-variant-numeric: tabular-nums;
}

.rule-number {
  display: flex;
  align-items: center;
  gap: 6px;
  color: var(--mower-text-muted);
  font-size: 12.5px;
  white-space: nowrap;
}

.rule-number > :last-child {
  flex: 1 1 auto;
  min-width: 0;
}

.inventory-number {
  color: var(--mower-text);
  font-size: 14px;
  font-weight: 650;
  font-variant-numeric: tabular-nums;
}

.rule-foot {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px 12px;
  padding-top: 6px;
  border-top: 1px solid var(--settings-border, rgba(128, 128, 128, 0.14));
}

.rule-operator {
  width: 11rem;
}

/* 添加规则：列表末尾的选择，选中关卡即添加。 */
.rule-add {
  width: min(22rem, 100%);
  margin-top: 10px;
}

.rule-add-text {
  margin-top: 12px;
}

.preview-card {
  margin-bottom: 20px;
}

.preview-card-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 12px var(--settings-row-inline, 16px) 10px;
}

.preview-card-title {
  font-size: 14px;
  font-weight: 600;
}

.preview-line {
  display: grid;
  grid-template-columns: 72px minmax(0, 1fr);
  align-items: start;
  gap: 10px;
}

/* 关卡名和掉落物组成一个标签。窄列内让文字换行，保留左侧图标。 */
.preview-line :deep(.n-space > div),
.preview-line :deep(.n-tag) {
  max-width: 100%;
}

.preview-line :deep(.n-tag) {
  height: auto;
  min-height: var(--n-height);
}

.preview-line :deep(.n-tag__content) {
  white-space: normal;
  overflow-wrap: anywhere;
  text-wrap: pretty;
  line-height: 1.6;
}

@media (max-width: 780px) {
  .rule-row--limit,
  .rule-row--ratio {
    grid-template-columns: minmax(0, 1fr) minmax(0, 1fr) 28px;
  }

  .rule-row--limit > .rule-item,
  .rule-row--ratio > .rule-member-stage,
  .rule-row--ratio > .rule-item {
    grid-column: 1 / -1;
  }

  .rule-row--ratio > .rule-score {
    grid-column: 1 / 3;
  }

  .preview-line {
    grid-template-columns: minmax(0, 1fr);
    gap: 4px;
  }
}
</style>
