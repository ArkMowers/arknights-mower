<script setup>
defineOptions({ name: 'MowerPlanPage' })

import { useConfigStore } from '@/stores/config'
import { useResolvedTheme } from '@/composables/theme'
import { usePlanStore, useRescuePlanStore } from '@/stores/plan'
import { useMowerStore } from '@/stores/mower'
import PlanFacilityLevels from '@/components/PlanFacilityLevels.vue'
import PlanAdvancedSettings from '@/components/PlanAdvancedSettings.vue'
import PlanOperatorSelect from '@/components/PlanOperatorSelect.vue'
import DropDown from '@/components/DropDown.vue'
import { storeToRefs } from 'pinia'
import { useRouter } from 'vue-router'
import { swap } from '@/utils/common'
import {
  OPERATOR_CONF_FIELDS,
  apply_operator_replace,
  collect_plan_operators
} from '@/utils/plan_edit'
import { createSaveCoordinator, drainConfigurationSaves } from '@/utils/configPersistence'
import { CONFIG_GENERATION_HEADER } from '@/composables/configProfiles'

const router = useRouter()
const config_store = useConfigStore()
const { free_blacklist: normal_free_blacklist, theme: themePreference } = storeToRefs(config_store)
const theme = useResolvedTheme(themePreference)

const { rescue = false } = defineProps({ rescue: Boolean })
const plan_store = rescue ? useRescuePlanStore() : usePlanStore()
provide('planStore', plan_store)
const rescue_ready = ref(!rescue)
// 救急排班第一次读取期间显示骨架屏；读取失败时只提示错误，不再显示骨架。
const rescue_loading = ref(rescue)
const mower_store = useMowerStore()
const { running } = storeToRefs(mower_store)
const import_saves = createSaveCoordinator(config_store, plan_store)
const {
  ling_xi,
  mood_limits,
  operator_mood_limits,
  resting_priority,
  resting_priority_replacement,
  free_room_exclusions,
  resting_standby,
  exhaust_require,
  rest_in_full,
  workaholic,
  backup_plans,
  sub_plan,
  refresh_trading,
  refresh_drained,
  ope_resting_priority,
  dorm_order,
  operators,
  plan
} = storeToRefs(plan_store)
const free_blacklist = rescue
  ? storeToRefs(plan_store).rescue_free_blacklist
  : normal_free_blacklist
const { load_plan, fill_empty } = plan_store

import {
  computed,
  defineAsyncComponent,
  inject,
  nextTick,
  onMounted,
  onUnmounted,
  provide,
  ref,
  shallowRef,
  watch,
  watchEffect
} from 'vue'
const axios = inject('axios')

const facility = ref('')
provide('facility', facility)
const preparing_income = ref(false)
const edit_locked = computed(() => import_saves.paused.value || preparing_income.value)
provide('planEditLocked', edit_locked)

import { useDialog, useMessage, NAlert } from 'naive-ui'

const plan_editor = ref(null)
const show_advanced_settings_dialog = ref(false)

const generating_image = ref(false)
const show_mood_limits_dialog = ref(false)

const message = useMessage()
const dialog = useDialog()

function requireEditing() {
  if (edit_locked.value) {
    message.warning('排班操作正在进行，请稍后再编辑')
    return false
  }
  return true
}

const restoring_running_plan = ref(false)

async function restoreRunningPlan() {
  if (rescue || !running.value || restoring_running_plan.value || edit_locked.value) return
  restoring_running_plan.value = true
  let keepPaused = false
  try {
    await import_saves.pauseAndDrain()
    await axios.post(`${import.meta.env.VITE_HTTP_URL}/plan/restore-running`)
    keepPaused = true
    sub_plan.value = 'main'
    await config_store.load_config()
    await load_plan()
    keepPaused = false
    message.success('已还原为当前运行排班表及高级设置')
  } catch (error) {
    const detail = error.response?.data?.error || error.message || '还原运行排班失败'
    message.error(
      keepPaused
        ? `排班及高级设置已还原，但读取失败，请刷新页面；自动保存已暂停：${detail}`
        : detail
    )
  } finally {
    if (!keepPaused) import_saves.resume()
    restoring_running_plan.value = false
  }
}

async function importMainPlan() {
  if (!rescue || !requireEditing()) return
  try {
    await import_saves.pauseAndDrain()
    await plan_store.import_main_plan()
    await plan_store.save_plan()
    message.success('已复制正常主表')
  } catch (error) {
    message.error(error.response?.data?.error || error.message || '导入主表失败')
  } finally {
    import_saves.resume()
  }
}

async function clearRescueBindings() {
  if (!rescue || !requireEditing()) return
  try {
    await import_saves.pauseAndDrain()
    plan_store.clear_rescue_bindings()
    await plan_store.save_plan()
    message.success('已清空绑组与普通替班，保留跑单人选及菲亚梅塔充能对象')
  } catch (error) {
    message.error(error.response?.data?.error || error.message || '清空失败')
  } finally {
    import_saves.resume()
  }
}

async function returnToSettings() {
  if (!requireEditing()) return
  try {
    await drainConfigurationSaves(config_store, plan_store)
    await router.push('/tasks/rescue')
  } catch (error) {
    message.error(error.message || '保存排班失败，请重试')
  }
}

async function beforeImport() {
  if (!requireEditing()) return false
  try {
    await import_saves.pauseAndDrain()
    return true
  } catch (error) {
    message.error(error.message || '排班导入前保存失败')
    return false
  }
}

// Select menus teleport to body; consider the toolbar controls and the popup "inside".
const sub_plan_dropdown_open = ref(false)
let running_status_timer

async function refreshRunningStatus() {
  try {
    await mower_store.get_running()
  } catch {
    running.value = false
  }
}

function onSubPlanShowUpdate(show) {
  // Naive UI closes single-select before emitting its value. Ignore that close.
  if (show) sub_plan_dropdown_open.value = true
}

function onSubPlanSelected() {
  sub_plan_dropdown_open.value = true
}

function onSubPlanOutsidePointer(event) {
  const target = event.target
  if (
    target instanceof Element &&
    target.closest('.mower-sub-plan-controls, .mower-sub-plan-menu')
  ) {
    return
  }
  sub_plan_dropdown_open.value = false
}

function onSubPlanKeydown(event) {
  if (event.key === 'Escape') sub_plan_dropdown_open.value = false
}

onMounted(async () => {
  if (rescue) {
    try {
      await Promise.all([load_plan(), plan_store.load_operators()])
      rescue_ready.value = true
    } catch (error) {
      message.error('救急排班加载失败：' + error.message)
    } finally {
      rescue_loading.value = false
    }
  }
  void refreshRunningStatus()
  running_status_timer = setInterval(refreshRunningStatus, 5000)
  document.addEventListener('pointerdown', onSubPlanOutsidePointer, true)
  document.addEventListener('keydown', onSubPlanKeydown, true)
})
onUnmounted(() => {
  clearInterval(running_status_timer)
  document.removeEventListener('pointerdown', onSubPlanOutsidePointer, true)
  document.removeEventListener('keydown', onSubPlanKeydown, true)
})

import { sleep } from '@/utils/sleep'
import { toBlob } from 'html-to-image'
import { useLoadingBar } from 'naive-ui'

const loading_bar = useLoadingBar()

import Bowser from 'bowser'

import { render_op_option, render_op_label } from '@/utils/op_select'
import { pinyin_match } from '@/utils/common'

async function save() {
  await drainConfigurationSaves(config_store, plan_store)
  await plan_store.save_plan()
  generating_image.value = true
  loading_bar.start()
  if (facility.value != '') {
    facility.value = ''
    await sleep(500)
  }
  const browser = Bowser.getParser(window.navigator.userAgent)
  if (browser.getEngine().name == 'WebKit') {
    await toBlob(plan_editor.value.outer)
  }
  const imageTheme = theme.value
  const blob = await toBlob(plan_editor.value.outer, {
    pixelRatio: 3,
    backgroundColor: imageTheme == 'light' ? '#ffffff' : '#000000',
    style: { margin: 0, padding: '8px 0' }
  })
  generating_image.value = false
  loading_bar.finish()
  const form_data = new FormData()
  form_data.append('img', blob)
  form_data.append('theme', imageTheme)
  const { data } = await axios.post(
    `${import.meta.env.VITE_HTTP_URL}/dialog/save/img${rescue ? '?rescue=1' : ''}`,
    form_data,
    {
      responseType: 'blob'
    }
  )
  const url = window.URL.createObjectURL(data)
  const link = document.createElement('a')
  link.href = url
  link.setAttribute('download', 'plan.jpg')
  document.body.appendChild(link)
  link.click()
  document.body.removeChild(link)
  window.URL.revokeObjectURL(url)
}

const mobile = inject('mobile')

const sub_plan_options = computed(() => {
  const result = [
    {
      label: '主表',
      value: 'main'
    }
  ]
  for (let i = 0; i < backup_plans.value.length; i++) {
    result.push({
      label: backup_plans.value[i].name,
      value: i
    })
  }
  return result
})

function create_sub_plan() {
  if (!requireEditing()) return
  backup_plans.value.push({
    group_ids: ['default'],
    type: 'global',
    conf: {
      exhaust_require: [],
      free_blacklist: [],
      ling_xi: ling_xi.value,
      mood_limits: null,
      operator_mood_limits: {},
      rest_in_full: [],
      resting_priority: [],
      resting_priority_replacement: [],
      free_room_exclusions: [],
      resting_standby: [],
      workaholic: [],
      refresh_trading: [],
      refresh_drained: [],
      ope_resting_priority: [],
      dorm_order: [],
      dorm_order_override: false,
      removed_operators: Object.fromEntries(OPERATOR_CONF_FIELDS.map((field) => [field, []]))
    },
    plan: fill_empty({}),
    trigger: {
      left: '',
      operator: '',
      right: ''
    },
    task: {},
    name: `plan${backup_plans.value.length}`
  })
  sub_plan.value = backup_plans.value.length - 1
}

function delete_sub_plan() {
  if (!requireEditing()) return
  backup_plans.value.splice(sub_plan.value, 1)
  sub_plan.value = 'main'
}

function update_dorm_order_override(value) {
  if (edit_locked.value) return
  if (sub_plan.value !== 'main') {
    current_conf.value.dorm_order_override = value.length > 0
  }
}

const current_conf = ref({
  ling_xi: ling_xi.value,
  mood_limits: mood_limits.value,
  operator_mood_limits: operator_mood_limits.value,
  rest_in_full: rest_in_full.value,
  resting_priority: resting_priority.value,
  resting_priority_replacement: resting_priority_replacement.value,
  free_room_exclusions: free_room_exclusions.value,
  resting_standby: resting_standby.value,
  workaholic: workaholic.value,
  exhaust_require: exhaust_require.value,
  refresh_trading: refresh_trading.value,
  dorm_order: dorm_order.value
})

const current_removed = computed(() => current_conf.value.removed_operators ?? {})

watchEffect(() => {
  if (sub_plan.value == 'main') {
    current_conf.value = {
      ling_xi: ling_xi.value,
      mood_limits: mood_limits.value,
      operator_mood_limits: operator_mood_limits.value,
      rest_in_full: rest_in_full.value,
      resting_priority: resting_priority.value,
      resting_priority_replacement: resting_priority_replacement.value,
      free_room_exclusions: free_room_exclusions.value,
      resting_standby: resting_standby.value,
      workaholic: workaholic.value,
      exhaust_require: exhaust_require.value,
      refresh_trading: refresh_trading.value,
      free_blacklist: free_blacklist.value,
      refresh_drained: refresh_drained.value,
      ope_resting_priority: ope_resting_priority.value,
      dorm_order: dorm_order.value
    }
  } else {
    current_conf.value = backup_plans.value[sub_plan.value].conf
  }
})

watchEffect(() => {
  if (sub_plan.value == 'main') {
    ling_xi.value = current_conf.value.ling_xi
    mood_limits.value = current_conf.value.mood_limits
    operator_mood_limits.value = current_conf.value.operator_mood_limits
    rest_in_full.value = current_conf.value.rest_in_full
    exhaust_require.value = current_conf.value.exhaust_require
    resting_priority.value = current_conf.value.resting_priority
    resting_priority_replacement.value = current_conf.value.resting_priority_replacement
    free_room_exclusions.value = current_conf.value.free_room_exclusions
    resting_standby.value = current_conf.value.resting_standby
    workaholic.value = current_conf.value.workaholic
    refresh_trading.value = current_conf.value.refresh_trading
    free_blacklist.value = current_conf.value.free_blacklist
    refresh_drained.value = current_conf.value.refresh_drained
    ope_resting_priority.value = current_conf.value.ope_resting_priority
    dorm_order.value = current_conf.value.dorm_order
  } else {
    backup_plans.value[sub_plan.value].conf = current_conf.value
  }
})

const show_trigger_editor = ref(false)
provide('show_trigger_editor', show_trigger_editor)

const show_name_editor = ref(false)
provide('show_name_editor', show_name_editor)

const show_replace_dialog = ref(false)
provide('show_replace_dialog', show_replace_dialog)

const show_task = ref(false)
provide('show_task', show_task)

const add_task = ref(false)
provide('add_task', add_task)

watch(edit_locked, (locked) => {
  if (!locked) return
  show_trigger_editor.value = false
  show_name_editor.value = false
  show_replace_dialog.value = false
  show_task.value = false
})

const replace_source = ref('')
const replace_target = ref('')

// 弹窗关闭（应用或取消）时清空选择，避免重开时旧 target 已进排班 → 误报重复守卫
watch(show_replace_dialog, (open) => {
  if (!open) {
    replace_source.value = ''
    replace_target.value = ''
  }
})

const validating_plan = ref(false)

async function validate_plan() {
  if (validating_plan.value) return
  validating_plan.value = true
  const feedback = { duration: 0, closable: true }
  let errorPrefix = '保存排班失败: '
  try {
    await nextTick()
    await plan_store.save_plan()
    await plan_store.wait_for_plan_save()
    errorPrefix = '验证失败: '
    const { data } = await axios.post(
      `${import.meta.env.VITE_HTTP_URL}/${rescue ? 'rescue-plan/validate' : 'validate-plan'}`,
      {},
      {
        headers: { token: token }
      }
    )
    for (const warning of data.warnings || []) {
      message.warning(warning, feedback)
    }
    if (data.status === 'incomplete') {
      message.warning(data.message, feedback)
    } else if (data.success) {
      message.success(data.message, { duration: 3000, closable: true })
    } else {
      message.error(data.message, feedback)
    }
  } catch (error) {
    const data = error.response?.data
    const detail = [data?.message, data?.error, error.message].find(
      (value) => typeof value === 'string' && value.trim()
    )
    message.error(errorPrefix + detail, feedback)
  } finally {
    validating_plan.value = false
  }
}

function replace_main_conf() {
  return {
    rest_in_full: rest_in_full.value,
    exhaust_require: exhaust_require.value,
    workaholic: workaholic.value,
    resting_priority: resting_priority.value,
    resting_priority_replacement: resting_priority_replacement.value,
    free_room_exclusions: free_room_exclusions.value,
    resting_standby: resting_standby.value,
    refresh_trading: refresh_trading.value,
    refresh_drained: refresh_drained.value,
    free_blacklist: free_blacklist.value,
    ope_resting_priority: ope_resting_priority.value,
    operator_mood_limits: operator_mood_limits.value
  }
}

const replace_plan_state = () => ({
  main_plan: plan.value,
  main_conf: replace_main_conf(),
  backup_plans: backup_plans.value
})

// 被替换侧只列排班里出现过的干员（防选了个不在排班里的干员变 no-op）
const replace_source_options = computed(() =>
  collect_plan_operators(replace_plan_state()).map((name) => ({ value: name, label: name }))
)

// 目标干员已在排班 → 提示（不硬禁：重复替换是合理需求）
const target_already_in_plan = computed(() => {
  const target = replace_target.value
  if (!target) return false
  return collect_plan_operators(replace_plan_state()).includes(target)
})

function do_replace() {
  if (!requireEditing()) return
  apply_operator_replace(replace_plan_state(), replace_source.value, replace_target.value)
  message.success('替换完成')
  show_replace_dialog.value = false
}

function apply_replace() {
  if (!requireEditing()) return
  if (!replace_source.value || !replace_target.value) {
    message.error('请选择源干员和目标干员')
    return
  }
  if (replace_source.value === replace_target.value) {
    message.error('源干员和目标干员不能相同')
    return
  }
  if (target_already_in_plan.value) {
    dialog.warning({
      title: '目标干员已在排班中',
      content:
        '目标干员已存在于排班（可能来自之前的替换，如主表换过、副表没换）。仍要执行的话会继续把排班里的源干员全部换成目标干员。',
      positiveText: '仍要替换',
      negativeText: '取消',
      onPositiveClick: do_replace
    })
    return
  }
  do_replace()
}

import DocumentExport from '@vicons/carbon/es/DocumentExport'
import DocumentImport from '@vicons/carbon/es/DocumentImport'
import IosArrowBack from '@vicons/ionicons4/es/IosArrowBack'
import IosArrowForward from '@vicons/ionicons4/es/IosArrowForward'
import CodeSlash from '@vicons/ionicons5/es/CodeSlash'
import Help from '@vicons/ionicons5/es/Help'
import TrashOutline from '@vicons/ionicons5/es/TrashOutline'
import AddTaskRound from '@vicons/material/es/AddTaskRound'
import RefreshRound from '@vicons/material/es/RefreshRound'
import PlusRound from '@vicons/material/es/PlusRound'
import Pencil from '@vicons/tabler/es/Pencil'
import UndoRound from '@vicons/material/es/UndoRound'

async function import_plan({ event }) {
  try {
    const msg = event.target.response
    if (msg == '排班已加载') {
      sub_plan.value = 'main'
      if (!rescue) await config_store.load_config()
      await load_plan()
      message.success('成功导入排班表！')
    } else {
      message.error(msg)
    }
  } catch (error) {
    message.error(error.message || '导入后读取排班失败')
  } finally {
    import_saves.resume()
  }
}

function import_error() {
  import_saves.resume()
  message.error('排班表上传失败')
}

const import_url = `${import.meta.env.VITE_HTTP_URL}/import${rescue ? '?rescue=1' : ''}`

const token = inject('token')

const PlanIncomeDialog = defineAsyncComponent(() => import('@/components/PlanIncomeDialog.vue'))
const income_open = ref(false)
const income_snapshot = shallowRef(null)
const income_error = ref('')
let income_preparation = 0
let income_original_facility = null

function closeIncome() {
  if (income_original_facility !== null) facility.value = income_original_facility
  income_original_facility = null
  income_preparation++
  income_open.value = false
  income_snapshot.value = null
  preparing_income.value = false
}
onUnmounted(closeIncome)

async function prepareIncome() {
  if (!requireEditing() || rescue || income_open.value) return
  const generation = ++income_preparation
  income_open.value = true
  preparing_income.value = true
  income_error.value = ''
  income_snapshot.value = null
  income_original_facility = facility.value
  try {
    const plan = JSON.parse(JSON.stringify(plan_store.build_plan()))
    plan.advanced_settings = JSON.parse(JSON.stringify(config_store.build_advanced_settings()))
    const { incomeWorkspace } = await import('@/riic/income')
    incomeWorkspace(plan)
    if (generation !== income_preparation) return
    const imageTheme = theme.value
    const label = sub_plan.value === 'main' ? '主表' : backup_plans.value[sub_plan.value].name
    facility.value = ''
    await nextTick()
    if (Bowser.getParser(window.navigator.userAgent).getEngine().name === 'WebKit') {
      await toBlob(plan_editor.value.outer)
    }
    const root = plan_editor.value.outer
    const rootRect = root.getBoundingClientRect()
    const rootStyle = getComputedStyle(root)
    const roomBounds = Object.fromEntries(
      [...root.querySelectorAll('[data-income-room]')].map((element) => {
        const rect = element.getBoundingClientRect()
        return [
          element.dataset.incomeRoom,
          {
            x: (rect.left - rootRect.left - parseFloat(rootStyle.paddingLeft)) * 3,
            y: (rect.top - rootRect.top - parseFloat(rootStyle.paddingTop) + 8) * 3,
            width: rect.width * 3,
            height: rect.height * 3
          }
        ]
      })
    )
    const capture = await toBlob(plan_editor.value.outer, {
      pixelRatio: 3,
      backgroundColor: imageTheme === 'light' ? '#ffffff' : '#000000',
      style: { margin: 0, padding: '8px 0' }
    })
    if (generation !== income_preparation) return
    if (!capture) throw new Error('原排班图片生成失败')
    const form = new FormData()
    form.append('img', capture)
    form.append('plan', JSON.stringify(plan))
    form.append('theme', imageTheme)
    const { data } = await axios.post(`${import.meta.env.VITE_HTTP_URL}/dialog/save/img`, form, {
      responseType: 'blob',
      timeout: 60000
    })
    if (generation === income_preparation)
      income_snapshot.value = { plan, image: data, theme: imageTheme, label, roomBounds }
  } catch (error) {
    if (generation === income_preparation) income_error.value = error.message || '排班快照准备失败'
  } finally {
    if (generation === income_preparation) {
      preparing_income.value = false
      if (income_original_facility !== null) facility.value = income_original_facility
      income_original_facility = null
    }
  }
}

const export_options = [
  {
    label: '导出JSON文件',
    key: 'json'
  }
]

async function export_json() {
  await drainConfigurationSaves(config_store, plan_store)
  await plan_store.save_plan()
  const { data } = await axios.get(
    `${import.meta.env.VITE_HTTP_URL}/${rescue ? 'rescue-plan' : 'export-json'}`,
    {
      responseType: 'blob'
    }
  )
  const url = window.URL.createObjectURL(data)
  const link = document.createElement('a')
  link.href = url
  link.setAttribute('download', 'plan.json')
  document.body.appendChild(link)
  link.click()
  document.body.removeChild(link)
  window.URL.revokeObjectURL(url)
}

function movePlanBackward() {
  if (!requireEditing()) return
  if (sub_plan.value !== 'main' && sub_plan.value > 0) {
    const currentIndex = sub_plan.value
    swap(currentIndex, currentIndex - 1, backup_plans.value)
    sub_plan.value = currentIndex - 1
  }
}

function movePlanForward() {
  if (!requireEditing()) return
  if (sub_plan.value !== 'main' && sub_plan.value < backup_plans.value.length - 1) {
    const currentIndex = sub_plan.value
    swap(currentIndex, currentIndex + 1, backup_plans.value)
    sub_plan.value = currentIndex + 1
  }
}
</script>

<template>
  <!-- 救急排班第一次读取时，操作栏照常显示但不可操作，下方的基建平面图画出房间框并占位。 -->
  <template v-if="rescue_ready || rescue_loading">
    <template v-if="rescue_ready">
      <trigger-dialog />
      <task-dialog />
      <rename-dialog />
    </template>
    <div
      class="plan-toolbar-viewport mx-auto mt-12"
      aria-label="排班操作栏"
      :inert="!rescue_ready || undefined"
    >
      <div class="plan-bar">
        <n-button-group class="plan-restore-group">
          <n-tooltip trigger="hover" placement="top">
            <template #trigger>
              <n-button
                class="plan-restore-button"
                :aria-label="rescue ? '返回自动救急' : '还原为当前运行排班表及高级设置'"
                :disabled="edit_locked || (!rescue && !running)"
                :loading="restoring_running_plan"
                @click="rescue ? returnToSettings() : restoreRunningPlan()"
              >
                <template #icon>
                  <n-icon><ios-arrow-back v-if="rescue" /><undo-round v-else /></n-icon>
                </template>
              </n-button>
            </template>
            {{
              rescue
                ? '返回自动救急'
                : running
                  ? '还原为当前运行排班表及高级设置'
                  : 'Mower 运行时可还原排班表及高级设置'
            }}
          </n-tooltip>
        </n-button-group>
        <n-button-group class="mower-sub-plan-controls plan-sort-controls">
          <n-button
            title="副表上移"
            aria-label="副表上移"
            :disabled="edit_locked || sub_plan == 'main' || sub_plan == 0"
            @click="movePlanBackward"
          >
            <template #icon>
              <n-icon><ios-arrow-back /></n-icon>
            </template>
          </n-button>
          <n-button
            title="副表下移"
            aria-label="副表下移"
            :disabled="edit_locked || sub_plan == 'main' || sub_plan == backup_plans.length - 1"
            @click="movePlanForward"
          >
            <template #icon>
              <n-icon><ios-arrow-forward /></n-icon>
            </template>
          </n-button>
        </n-button-group>
        <n-button-group class="mower-sub-plan-controls">
          <n-select
            v-model:value="sub_plan"
            :show="sub_plan_dropdown_open"
            style="width: 150px"
            :options="sub_plan_options"
            :menu-props="{ class: 'mower-sub-plan-menu' }"
            @update:show="onSubPlanShowUpdate"
            @update:value="onSubPlanSelected"
          />
          <n-button :disabled="edit_locked || sub_plan == 'main'" @click="show_name_editor = true">
            <template #icon>
              <n-icon>
                <Pencil />
              </n-icon>
            </template>
          </n-button>
        </n-button-group>
        <n-button-group>
          <n-button title="新建副表" :disabled="edit_locked" @click="create_sub_plan">
            <template #icon>
              <n-icon :size="22"><plus-round /></n-icon>
            </template>
            新建副表
          </n-button>
          <n-button
            v-if="sub_plan == 'main'"
            title="验证排班"
            :loading="validating_plan"
            :disabled="validating_plan"
            @click="validate_plan"
          >
            <template #icon>
              <n-icon><help /></n-icon>
            </template>
            验证排班
          </n-button>
          <n-button
            v-else
            title="编辑触发条件"
            :disabled="edit_locked"
            @click="show_trigger_editor = true"
          >
            <template #icon>
              <n-icon><code-slash /></n-icon>
            </template>
            编辑触发条件
          </n-button>
          <n-button
            v-if="sub_plan == 'main'"
            title="一键替换干员"
            :disabled="edit_locked"
            @click="show_replace_dialog = true"
          >
            <template #icon>
              <n-icon><refresh-round /></n-icon>
            </template>
            一键替换干员
          </n-button>
          <n-button v-else title="编辑任务" :disabled="edit_locked" @click="show_task = true">
            <template #icon>
              <n-icon><add-task-round /></n-icon>
            </template>
            编辑任务
          </n-button>
          <n-button
            title="删除此副表"
            :disabled="edit_locked || sub_plan == 'main'"
            @click="delete_sub_plan"
          >
            <template #icon>
              <n-icon><trash-outline /></n-icon>
            </template>
            删除此副表
          </n-button>
        </n-button-group>
        <component
          :is="rescue ? DropDown : 'div'"
          v-bind="
            rescue
              ? {
                  select: importMainPlan,
                  options: [{ label: '导入主表', key: 'main', disabled: edit_locked }]
                }
              : {}
          "
        >
          <n-upload
            :disabled="edit_locked"
            :on-before-upload="beforeImport"
            style="width: auto"
            :action="import_url"
            :headers="
              () => ({
                token,
                [CONFIG_GENERATION_HEADER]: axios.defaults.headers.common[CONFIG_GENERATION_HEADER]
              })
            "
            :show-file-list="false"
            name="img"
            @finish="import_plan"
            @error="import_error"
          >
            <n-button title="导入排班" :disabled="edit_locked">
              <template #icon>
                <n-icon><document-import /></n-icon>
              </template>
              导入排班
            </n-button>
          </n-upload>
        </component>
        <drop-down :select="export_json" :options="export_options">
          <n-button
            title="导出图片"
            @click="save"
            :loading="generating_image"
            :disabled="generating_image"
          >
            <template #icon>
              <n-icon><document-export /></n-icon>
            </template>
            导出图片
          </n-button>
        </drop-down>
      </div>
    </div>
  </template>
  <template v-if="rescue_ready">
    <PlanIncomeDialog
      v-if="income_open"
      :snapshot="income_snapshot"
      :preparing="preparing_income"
      :prepare-error="income_error"
      @close="closeIncome"
    />
    <plan-editor ref="plan_editor" class="w-980 mx-auto mw-980 px-12" />
    <div v-if="!rescue" class="plan-advanced-actions w-980 mx-auto px-12 mw-980">
      <n-button @click="show_advanced_settings_dialog = true">高级设置</n-button>
      <n-button @click="show_mood_limits_dialog = true"> 设置心情上下限 </n-button>
      <n-button
        type="success"
        :disabled="edit_locked"
        :loading="preparing_income"
        @click="prepareIncome"
      >
        计算收益
      </n-button>
      <PlanFacilityLevels class="inline-power" />
    </div>
    <PlanFacilityLevels v-if="rescue" class="w-980 mx-auto px-12 mw-980" />
    <n-form
      class="w-980 mx-auto mb-12 px-12 mw-980"
      :label-placement="mobile ? 'top' : 'left'"
      :show-feedback="false"
      label-width="160"
      label-align="left"
    >
      <n-form-item v-if="!rescue">
        <template #label
          ><span>需要回满心情的干员</span><help-text>回满目标为当前心情上限。</help-text></template
        >
        <PlanOperatorSelect
          :disabled="edit_locked"
          :backup="!rescue && sub_plan !== 'main'"
          v-model="current_conf.rest_in_full"
          v-model:removed="current_removed.rest_in_full"
        ></PlanOperatorSelect>
      </n-form-item>
      <n-form-item v-if="!rescue">
        <template #label>
          <span>需要用尽心情的干员</span>
          <help-text>
            用尽按当前心情下限计算， 优先取得替班；被占用时先换替班，否则叫回占用组。
          </help-text>
        </template>
        <PlanOperatorSelect
          :disabled="edit_locked"
          :backup="!rescue && sub_plan !== 'main'"
          v-model="current_conf.exhaust_require"
          v-model:removed="current_removed.exhaust_require"
        ></PlanOperatorSelect>
      </n-form-item>
      <n-form-item v-if="!rescue">
        <template #label>
          <span>宿舍高优先级干员</span>
          <help-text>
            <p>
              高优干员 → 普通主班 → 低优干员 → 高优替班 → 候补 → 普通替班 →
              空闲；高优干员按名单从前到后排序，其余同级距心情上限更远者优先。
            </p>
            <p>
              只影响分床和单回，不改变下班顺序。拖动名单可调整高优干员的先后；入住、离宿或恢复配置变化时按此顺序分配单回，普通床位仍受保位规则约束。
            </p>
            <p>
              动态选择的干员达到或超过个人心情上限后，按普通空闲级参与分床和保床；固定宿舍岗位及宿舍保留干员除外。
            </p>
          </help-text>
        </template>
        <PlanOperatorSelect
          :disabled="edit_locked"
          :backup="!rescue && sub_plan !== 'main'"
          v-model="current_conf.ope_resting_priority"
          v-model:removed="current_removed.ope_resting_priority"
        ></PlanOperatorSelect>
      </n-form-item>
      <n-form-item v-if="!rescue">
        <template #label>
          <span>宿舍低优先级干员</span>
          <help-text>
            适用于主班、替班和空闲干员，低于普通主班、高于高优替班；同级距心情上限更远者优先。已入住的未恢复床位受保护，替班仍保留原有身份，仅使用普通
            Free 容量。主班需有床才能下班，不改变下班顺序。
          </help-text>
        </template>
        <PlanOperatorSelect
          :disabled="edit_locked"
          :backup="!rescue && sub_plan !== 'main'"
          v-model="current_conf.resting_priority"
          v-model:removed="current_removed.resting_priority"
        ></PlanOperatorSelect>
      </n-form-item>
      <n-form-item v-if="!rescue">
        <template #label>
          <span>宿舍高优先级替班</span>
          <help-text
            >仅替班生效，低于低优主班、高于候补；同级距心情上限更远者优先。可使用已开放的绑组动态
            Free
            床位，也可接管候补、普通替班和空闲干员的床位。更高优先级的恢复申请者可将其换出，同级保留原住客；固定驻员、宿舍保留和任务预约规则继续生效。</help-text
          >
        </template>
        <PlanOperatorSelect
          :disabled="edit_locked"
          :backup="!rescue && sub_plan !== 'main'"
          v-model="current_conf.resting_priority_replacement"
          v-model:removed="current_removed.resting_priority_replacement"
        ></PlanOperatorSelect>
      </n-form-item>
      <n-form-item v-if="!rescue">
        <template #label>
          <span>宿舍休息候补干员</span>
          <help-text>
            任意干员均可填写，恢复优先级低于高优替班、高于普通替班，不随心情临时升为低优。

            <p>
              符合待命条件的工作主班有床休息，无床或被更高优接管后待命；需有正常优先级主班在休息，绑组随组回班；未绑组在宿舍按自身恢复时间回班，已回满的待命主班单独回班，未回满者随下一批回班。待命不恢复心情；固定宿舍、用尽、回满和零心情工作规则独立生效。
            </p>
          </help-text>
        </template>
        <PlanOperatorSelect
          :disabled="edit_locked"
          :backup="!rescue && sub_plan !== 'main'"
          v-model="current_conf.resting_standby"
          v-model:removed="current_removed.resting_standby"
        ></PlanOperatorSelect>
      </n-form-item>
      <n-form-item>
        <template #label>
          <span>0心情工作的干员</span><help-text>心情涣散状态仍能触发技能的干员</help-text>
        </template>
        <PlanOperatorSelect
          :disabled="edit_locked"
          :backup="!rescue && sub_plan !== 'main'"
          v-model="current_conf.workaholic"
          v-model:removed="current_removed.workaholic"
        ></PlanOperatorSelect>
      </n-form-item>
      <n-form-item>
        <template #label>
          <span>宿舍黑名单</span>
          <help-text>
            不参与动态分床和补床，固定宿舍岗位不受影响。
            但书、龙舌兰、佩佩、可露希尔心情达到个人上限的 80%
            时默认跳过新入住，已入住的干员可以继续休息。
          </help-text>
        </template>
        <PlanOperatorSelect
          :disabled="edit_locked"
          :backup="!rescue && sub_plan !== 'main'"
          v-model="current_conf.free_blacklist"
          v-model:removed="current_removed.free_blacklist"
        ></PlanOperatorSelect>
      </n-form-item>
      <n-form-item v-if="!rescue">
        <template #label>
          <span>宿舍保留干员</span>
          <help-text>
            名单内干员不会被自动清退为空闲，可按恢复优先级换床、换宿舍或合法上班。
            达到个人心情上限或令夕上限但暂时不能合法上班时继续留宿，不因回满而降低恢复优先级。
            未配置工作主岗位的干员占用动态 Free
            床位；切表后空闲且没有明确安排时，即使心情已满也会安排入住。
            切出后若生效名单不再保留该干员，且没有工作主岗位或其他明确安排，则从动态床位清退为空闲，无须先回满。
          </help-text>
        </template>
        <PlanOperatorSelect
          :disabled="edit_locked"
          :backup="sub_plan !== 'main'"
          v-model="current_conf.free_room_exclusions"
          v-model:removed="current_removed.free_room_exclusions"
        ></PlanOperatorSelect>
      </n-form-item>
      <n-form-item v-if="!rescue">
        <template #label>
          <span>跑单时间刷新干员</span>
          <help-text>
            <p>贸易站外影响贸易效率的干员</p>
            <p>
              默认情况下，mower 只在贸易站内干员换班后重读所有贸易站的订单剩余时间。<br />
              若有贸易站外的干员影响贸易效率，且与贸易站内的干员不在一组，则需写入此选项中。
            </p>
          </help-text>
        </template>
        <PlanOperatorSelect
          :disabled="edit_locked"
          :backup="!rescue && sub_plan !== 'main'"
          v-model="current_conf.refresh_trading"
          v-model:removed="current_removed.refresh_trading"
        ></PlanOperatorSelect>
      </n-form-item>
      <n-form-item v-if="!rescue">
        <template #label>
          <span>用尽刷新</span>
          <help-text>
            <p>会影响用尽干员心情消耗速率的干员</p>
            <p>在填入该选项的干员上下班后，会重新读取用尽干员的下班时间</p>
          </help-text>
        </template>
        <PlanOperatorSelect
          :disabled="edit_locked"
          :backup="!rescue && sub_plan !== 'main'"
          v-model="current_conf.refresh_drained"
          v-model:removed="current_removed.refresh_drained"
        ></PlanOperatorSelect>
      </n-form-item>
      <n-form-item>
        <template #label>
          <span>宿舍优先级排序</span>
          <help-text>
            默认 1→2→3→4
            为各宿舍高优位，可手动插入低优位。未选择的低优位排在末尾。副表留空继承，覆盖生效顺序时重排宿舍；日常不反复搬床。
          </help-text>
        </template>
        <slick-dorm-select
          :disabled="edit_locked"
          v-model="current_conf.dorm_order"
          room-only
          include-low
          @update:model-value="update_dorm_order_override"
        ></slick-dorm-select>
      </n-form-item>
    </n-form>
    <div v-if="rescue" class="w-980 mx-auto mb-12 px-12 mw-980">
      <n-space align="center">
        <n-button :disabled="edit_locked" @click="clearRescueBindings">清空绑组与普通替班</n-button>
        <span>清理救急主表及全部副表，保留跑单干员和菲亚梅塔充能对象。</span>
      </n-space>
    </div>
    <div v-if="rescue" class="w-980 mx-auto mt-12 mb-12 px-12 mw-980">
      <n-alert title="救急排班说明" type="info">
        <n-space vertical :size="6">
          <div>
            此页编辑独立的救急主表和副表，修改会自动保存。初始化时，至少两个休息组的主班低于各自救急线且普通轮休无法安排休息，才会启动自动救急。运行中用尽下班受阻时，若主班还在原岗位、实测心情为
            0，且已有的工作倒计时已结束，单组也会复查能否启动救急。
          </div>
          <div>
            空普通工作设施或空岗位沿用正常表对应配置；已填写干员但替班名单为空时，不继承正常替班。设施类型、岗位数及产物仍需与双方副表生效后的正常表一致。加工站和训练室保留专项配置与训练保护。排班校验先检查救急主副表自身，有副表条件时在初始化实测后核对双方生效排班。
          </div>
          <div>
            进入救急后立即按救急表部署全部已配置工作岗位，不因心情未知或任务预约暂缓。训练室正在训练、受保护或房态不可靠时整房跳过，也不从其他房间间接调走其驻员，其他房间继续；训练室空闲且未受保护时照常部署。后续加工及专精仍按原任务执行。
          </div>
          <div>
            跑单人选、宿管及菲亚梅塔的位置和充能对象须在救急表中独立填写。Free
            床位优先恢复正常主班，剩余空位按正常排班优先级补入替班或空闲干员。
          </div>
          <div>
            沿用岗位配置后仍按现有救急接替规则执行，不表示继续正常普通轮休。救急驻员支持绑组和普通替班；未配置普通替班的驻员持续工作。跑单和菲亚充能仍使用救急表各自的人选。
          </div>
          <div>
            “导入排班”读取完整排班文件；右侧下拉的“导入主表”只复制正常主表，保留救急副表。“导出图片”和“导出JSON文件”均携带完整救急排班。
          </div>
          <div>
            自动救急开关位于 Mower 设置 →
            基建设置，不随正常排班导入导出。救急期间冻结正常副表，正常排班可接回周转后退出，仍需恢复的组继续休息。
          </div>
        </n-space>
      </n-alert>
    </div>
    <n-modal
      v-model:show="show_advanced_settings_dialog"
      :auto-focus="false"
      preset="card"
      title="高级设置"
      :style="{ width: '800px', maxWidth: 'calc(100vw - 24px)' }"
      :content-style="{ maxHeight: '75vh', overflowY: 'auto' }"
    >
      <PlanAdvancedSettings :disabled="edit_locked" />
      <template #footer>
        <n-space justify="end">
          <n-button @click="show_advanced_settings_dialog = false">完成</n-button>
        </n-space>
      </template>
    </n-modal>
    <n-modal
      v-model:show="show_mood_limits_dialog"
      :auto-focus="false"
      preset="card"
      title="设置心情上下限"
      :style="{ width: '680px', maxWidth: 'calc(100vw - 24px)' }"
      :content-style="{ maxHeight: '70vh', overflowY: 'auto' }"
    >
      <n-form label-placement="top" :show-feedback="false">
        <n-form-item>
          <template #label>
            <span>令夕模式</span>
            <help-text>
              <div>令夕上班时起作用</div>
              <div>启动Mower前需要手动对齐心情</div>
              <div>感知：夕心情-令心情=12</div>
              <div>烟火：令心情-夕心情=12</div>
              <div>均衡：夕令心情一样</div>
              <div>个人设置优先于令夕模式，令夕模式优先于全体设置。</div>
            </help-text>
          </template>
          <n-radio-group v-model:value="current_conf.ling_xi" :disabled="edit_locked">
            <n-space>
              <n-radio :value="1">感知信息</n-radio>
              <n-radio :value="2">人间烟火</n-radio>
              <n-radio :value="3">均衡模式</n-radio>
            </n-space>
          </n-radio-group>
        </n-form-item>
        <n-form-item label="自定义上下限">
          <mood-limits-editor
            v-model:defaults="current_conf.mood_limits"
            v-model:overrides="current_conf.operator_mood_limits"
            :disabled="edit_locked"
            :operators="operators"
            :is-backup="sub_plan !== 'main'"
          />
        </n-form-item>
      </n-form>
      <template #footer>
        <n-space justify="end">
          <n-button @click="show_mood_limits_dialog = false">完成</n-button>
        </n-space>
      </template>
    </n-modal>
    <n-modal
      v-model:show="show_replace_dialog"
      preset="card"
      title="一键替换干员"
      :style="{ width: '560px' }"
    >
      <n-alert title="警告" type="warning">
        该操作会一键替换主表+副表所有干员名字，不可逆，使用前最好复制现有排班表，以防出错
      </n-alert>
      <div class="replace-flow">
        <div class="replace-side">
          <div class="replace-side-label">被替换干员（排班中已有）</div>
          <n-select
            v-model:value="replace_source"
            :disabled="edit_locked"
            :options="replace_source_options"
            placeholder="选择排班中的干员"
            filterable
            :filter="(p, o) => pinyin_match(o.label, p)"
            :render-label="render_op_label"
            :render-option="render_op_option"
          />
        </div>
        <svg
          class="replace-arrow"
          width="24"
          height="24"
          viewBox="0 0 24 24"
          fill="none"
          aria-hidden="true"
        >
          <path
            d="M5 12h13m-5-5 5 5-5 5"
            stroke="currentColor"
            stroke-width="2"
            stroke-linecap="round"
            stroke-linejoin="round"
          />
        </svg>
        <div class="replace-side">
          <div class="replace-side-label">替换为（全部干员池）</div>
          <n-select
            v-model:value="replace_target"
            :disabled="edit_locked"
            :options="operators"
            placeholder="选择目标干员"
            filterable
            :filter="(p, o) => pinyin_match(o.label, p)"
            :render-label="render_op_label"
            :render-option="render_op_option"
          />
        </div>
      </div>
      <n-alert
        v-if="target_already_in_plan"
        title="目标干员已在排班中"
        type="warning"
        class="replace-duplicate"
      >
        目标干员已存在于排班（可能来自之前的替换，如主表换过、副表没换）。仍可替换：点「替换」后确认即可继续。
      </n-alert>
      <template #footer>
        <n-space justify="end">
          <n-button @click="show_replace_dialog = false">取消</n-button>
          <n-button type="primary" :disabled="edit_locked" @click="apply_replace">替换</n-button>
        </n-space>
      </template>
    </n-modal>
  </template>
  <plan-editor v-else-if="rescue_loading" placeholder class="w-980 mx-auto mw-980 px-12" />
</template>

<style scoped lang="scss">
.plan-advanced-actions.mx-auto {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 12px;
  margin-bottom: 12px;
}

.inline-power {
  margin: 0;
}

.w-980 {
  width: 100%;
  max-width: 980px;
}

.mx-auto {
  margin: 0 auto;
}

.mt-12 {
  margin-top: 12px;
}

.mb-12 {
  margin-bottom: 12px;
}

.px-12 {
  padding: 0 12px;
}

.mw-980 {
  min-width: 980px;
}

.plan-restore-button {
  min-width: 34px;
  padding: 0 6px;
}

.plan-restore-group {
  flex-shrink: 0;
}

/* 操作栏固定 52px 高：页面放在纵向 flex 的滚动容器里，内容比窗口长时操作栏原本会被压到
   最小高度，内容短时（如救急排班读取中只有平面图）又会撑高，下面的平面图随之上下移动。 */
.plan-toolbar-viewport {
  box-sizing: border-box;
  position: sticky;
  top: 0;
  z-index: 10;
  flex: none;
  width: calc(100% - 16px);
  max-width: 1180px;
  height: 52px;
  overflow-x: auto;
  overflow-y: hidden;
  padding: 8px 0 12px;
  background-color: var(--n-color, #fff);
  scrollbar-width: thin;
  scrollbar-color: #a0a7a5 transparent;
  overscroll-behavior-x: contain;
}

.plan-bar {
  box-sizing: border-box;
  display: flex;
  flex-direction: row;
  flex-wrap: nowrap;
  width: max-content;
  min-width: 100%;
  min-height: 36px;
  gap: clamp(2px, 0.3vw, 5px);
  padding: 0 8px;
  align-items: center;
  justify-content: center;
  white-space: nowrap;
  overflow: visible;
}

.plan-bar > * {
  flex-shrink: 0;
}

.plan-bar :deep(.n-button) {
  padding-inline: clamp(5px, 0.45vw, 9px);
  min-width: 0;
}

.plan-sort-controls :deep(.n-button) {
  width: 32px;
  min-width: 32px;
  padding-inline: 5px;
}

.plan-bar :deep(.n-button__content) {
  gap: 4px;
}

.replace-flow {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-top: 12px;
}

.replace-side {
  flex: 1;
  min-width: 0;
}

.replace-side-label {
  margin-bottom: 6px;
  font-size: 13px;
  color: rgb(153, 153, 153);
}

.replace-arrow {
  flex-shrink: 0;
  color: rgb(153, 153, 153);
}

.replace-duplicate {
  margin-top: 12px;
}
</style>
