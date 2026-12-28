<script setup>
import AddOutline from '@vicons/ionicons5/es/AddOutline'
import TrashOutline from '@vicons/ionicons5/es/TrashOutline'
import TaskField from '@/configuration/kit/TaskField.vue'
import { storeToRefs } from 'pinia'
import { computed, inject, ref, watch } from 'vue'
import { useConfigStore } from '@/stores/config'
import { useResourceVersionStore } from '@/stores/resourceVersion'

// 刷理智方案：part 为 plan 时选择、新建或删除方案；为 fallback 时设置活动结束后切换到的方案。
// 两部分都是设置行，放在同一组中，方案的选择和它活动结束后的去向在一处设置。
const props = defineProps({
  part: {
    type: String,
    default: 'plan',
    validator: (value) => ['plan', 'fallback'].includes(value)
  }
})

const store = useConfigStore()
const resourceVersion = useResourceVersionStore()
const {
  maa_weekly_plan,
  maa_weekly_plan_active,
  maa_weekly_plan_options,
  maa_weekly_plan_activity_fallbacks,
  maa_weekly_plan_activity_switch_times,
  maa_weekly_plan_activity_end_times,
  maa_event_shop
} = storeToRefs(store)
const { update_weekly_plan_active, delete_weekly_plan, update_weekly_plan_activity_fallback } =
  store

const loading = inject('weeklyPlanPending', ref(false))
const error = ref('')
if (props.part === 'fallback') {
  watch(
    () => resourceVersion.info.current_version,
    async () => {
      try {
        await store.refresh_weekly_plan_metadata()
      } catch {
        error.value = '活动结束时间读取失败，请重新打开周计划'
      }
    }
  )
}
// 新建和删除方案在方案下拉菜单的底部；点击后弹出小窗填写名称或确认删除。
// 新方案复制当前方案的周计划。
const dialog = ref('')
const newPlanName = ref('')
const planName = computed(() => newPlanName.value.trim())
const duplicatePlanName = computed(
  () =>
    planName.value !== '' &&
    (planName.value === maa_weekly_plan_active.value ||
      maa_weekly_plan_options.value.includes(planName.value))
)

function openDialog(kind) {
  if (loading.value) return
  newPlanName.value = ''
  error.value = ''
  dialog.value = kind
}

const fallbackValue = computed(
  () => maa_weekly_plan_activity_fallbacks.value?.[maa_weekly_plan_active.value] || null
)
const fallbackTime = computed(() => {
  const active = maa_weekly_plan_active.value
  const timestamp =
    maa_weekly_plan_activity_switch_times.value?.[active] ||
    maa_weekly_plan_activity_end_times.value?.[active]
  return timestamp ? timestamp * 1000 : null
})

const options = computed(() =>
  maa_weekly_plan_options.value.map((item) => ({
    label: item,
    value: item
  }))
)

const canDelete = computed(
  () => maa_weekly_plan_options.value.length > 1 && Boolean(maa_weekly_plan_active.value)
)
const fallbackOptions = computed(() =>
  options.value.filter((option) => option.value !== maa_weekly_plan_active.value)
)
const hasFallbackTarget = computed(() => Boolean(fallbackValue.value))
const fallbackTimeIsCustom = computed(() =>
  Boolean(maa_weekly_plan_activity_switch_times.value?.[maa_weekly_plan_active.value])
)

const shopSwitchEnabled = computed({
  get: () =>
    Boolean(maa_weekly_plan_active.value) &&
    maa_event_shop.value?.switch_source === maa_weekly_plan_active.value,
  set: (enabled) => {
    if (loading.value) return
    if (enabled) maa_event_shop.value.switch_source = maa_weekly_plan_active.value
    else if (shopSwitchEnabled.value) maa_event_shop.value.switch_source = ''
  }
})

async function applyPlan(value, isNew = false) {
  if (loading.value) return false
  const key = typeof value === 'string' ? value.trim() : ''
  if (!key) {
    error.value = '周计划方案不能为空'
    return
  }

  loading.value = true
  error.value = ''
  try {
    if (isNew) await update_weekly_plan_active(key, maa_weekly_plan.value, { createOnly: true })
    else await update_weekly_plan_active(key)
    return true
  } catch (e) {
    error.value = e?.response?.data?.message || e?.response?.data?.error || e?.message || String(e)
    return false
  } finally {
    loading.value = false
  }
}

async function handleSelect(value) {
  if (!value || value === maa_weekly_plan_active.value) return
  await applyPlan(value, false)
}

async function createPlan() {
  if (!planName.value || duplicatePlanName.value) return
  if (await applyPlan(planName.value, true)) {
    dialog.value = ''
    newPlanName.value = ''
  }
}

async function handleDelete() {
  if (loading.value || !canDelete.value) return
  dialog.value = ''
  loading.value = true
  error.value = ''
  try {
    await delete_weekly_plan(maa_weekly_plan_active.value)
  } catch (e) {
    error.value = e?.response?.data?.error || e?.message || String(e)
  } finally {
    loading.value = false
  }
}

async function handleFallback(value) {
  if (loading.value) return
  loading.value = true
  error.value = ''
  try {
    await update_weekly_plan_activity_fallback(value || '')
  } catch (e) {
    error.value = e?.response?.data?.error || e?.message || String(e)
  } finally {
    loading.value = false
  }
}

async function handleFallbackTime(value) {
  if (loading.value || !fallbackValue.value) return
  loading.value = true
  error.value = ''
  try {
    await update_weekly_plan_activity_fallback(
      fallbackValue.value,
      value == null ? null : Math.floor(value / 1000)
    )
  } catch (e) {
    error.value = e?.response?.data?.error || e?.message || String(e)
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <TaskField v-if="part === 'plan'" label="当前方案">
    <n-select
      :value="maa_weekly_plan_active || null"
      :options="options"
      :loading="loading"
      :disabled="loading"
      :consistent-menu-width="false"
      placeholder="选择方案"
      aria-label="当前方案"
      @update:value="handleSelect"
    >
      <template #action>
        <div class="weekly-plan-actions">
          <n-button
            text
            type="primary"
            size="small"
            :disabled="loading"
            @click="openDialog('create')"
          >
            <template #icon><n-icon :component="AddOutline" /></template>
            新建方案
          </n-button>
          <n-button
            text
            type="error"
            size="small"
            :disabled="!canDelete || loading"
            :aria-label="`删除方案${maa_weekly_plan_active || ''}`"
            @click="openDialog('delete')"
          >
            <template #icon><n-icon :component="TrashOutline" /></template>
            删除当前方案
          </n-button>
        </div>
      </template>
    </n-select>
    <template #hint>
      <span v-if="error && dialog !== 'create'" class="selector-error" role="alert">{{
        error
      }}</span>
      <span v-else>每天的关卡、库存选关与活动结束后的切换随方案保存</span>
    </template>
  </TaskField>
  <n-modal
    v-if="part === 'plan'"
    :show="Boolean(dialog)"
    preset="card"
    :title="dialog === 'delete' ? '删除方案' : '新建方案'"
    :style="{ width: 'min(360px, calc(100vw - 32px))' }"
    @update:show="(show) => !show && (dialog = '')"
  >
    <form v-if="dialog === 'create'" class="weekly-plan-dialog" @submit.prevent="createPlan">
      <n-input
        v-model:value="newPlanName"
        placeholder="方案名称"
        :input-props="{ 'aria-label': '新方案名称' }"
      />
      <p class="weekly-plan-dialog-hint">复制当前方案的周计划，创建后切换到新方案。</p>
      <p v-if="duplicatePlanName || error" class="selector-error" role="alert">
        {{ duplicatePlanName ? '方案名称已存在，请使用其他名称。' : error }}
      </p>
      <div class="weekly-plan-dialog-actions">
        <n-button @click="dialog = ''">取消</n-button>
        <n-button
          type="primary"
          attr-type="submit"
          :disabled="!planName || duplicatePlanName || loading"
          :loading="loading"
        >
          创建
        </n-button>
      </div>
    </form>
    <div v-else class="weekly-plan-dialog">
      <p class="weekly-plan-dialog-hint">
        删除方案“{{ maa_weekly_plan_active }}”及其周计划和库存选关规则？
      </p>
      <div class="weekly-plan-dialog-actions">
        <n-button @click="dialog = ''">取消</n-button>
        <n-button type="error" :disabled="loading" @click="handleDelete">删除</n-button>
      </div>
    </div>
  </n-modal>
  <template v-else>
    <TaskField
      label="活动结束后切换到"
      help="当前方案包含的活动关卡全部结束后，在实际刷理智前自动切换到这个方案；留空则不切换。"
    >
      <n-select
        :value="fallbackValue"
        :options="fallbackOptions"
        :loading="loading"
        :disabled="loading || !fallbackOptions.length"
        clearable
        :placeholder="fallbackOptions.length ? '选择方案' : '请先创建另一个方案'"
        aria-label="活动结束后切换到的方案"
        @update:value="handleFallback"
      />
    </TaskField>
    <TaskField
      v-if="hasFallbackTarget"
      label="切换时间"
      :hint="
        fallbackTimeIsCustom
          ? '切到其他方案后清除自定时间，切回时按活动结束时间计算'
          : '默认为活动关卡最晚的结束时间'
      "
      help="手动切换或商店兑换完成后提前切换也会清除自定时间。手动清空时间可恢复活动结束时间。按本机时区显示，实际切换时使用服务器时间校正本机时间误差。"
    >
      <n-date-picker
        :value="fallbackTime"
        type="datetime"
        clearable
        :disabled="!hasFallbackTarget || loading"
        placeholder="所选关卡无活动结束时间"
        :input-props="{ 'aria-label': '方案切换时间' }"
        @update:value="handleFallbackTime"
      />
    </TaskField>
    <TaskField
      v-if="hasFallbackTarget || shopSwitchEnabled"
      label="有限商品兑换完毕后提前切换"
      inline
      help="使用上方的切换目标，需要启用活动商店兑换；兑换中断或货币不足时不切换，关闭后仍保留定时切换。"
      :disabled="!hasFallbackTarget && !shopSwitchEnabled"
    >
      <n-switch
        v-model:value="shopSwitchEnabled"
        :disabled="loading || (!hasFallbackTarget && !shopSwitchEnabled)"
        aria-label="活动商店兑换完成后切换方案"
      />
    </TaskField>
    <div v-if="error" class="selector-error task-field--wide" role="alert">{{ error }}</div>
  </template>
</template>

<style scoped>
.weekly-plan-actions {
  display: flex;
  justify-content: space-between;
  gap: 12px;
}

.weekly-plan-dialog {
  display: grid;
  gap: 10px;
  margin: 0;
}

.weekly-plan-dialog-hint {
  margin: 0;
  color: var(--mower-text-muted);
  font-size: 12.5px;
}

.weekly-plan-dialog-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}

.selector-error {
  color: var(--mower-error);
  font-size: 12.5px;
}
</style>
