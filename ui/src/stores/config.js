import { isRelayPage } from '@/utils/instanceToken'
import axios from 'axios'
import { normalizePerformanceMode, performanceProfile } from '@/utils/performanceProfile'
import { defineStore } from 'pinia'
import { editDeviceDraft } from '@/utils/deviceSettings'
import { awardFields } from '@/configuration/maaRewards'
import { computed, inject, reactive, ref, shallowRef, toRefs, watch, watchEffect } from 'vue'
import { createWorkshopState } from '@/utils/workshopConfig'
import { configPatch, configSnapshot, reconcileConfig } from '@/utils/configPatch'

export const useConfigStore = defineStore('config', () => {
  const defaultLaunchCommand =
    'input keyevent KEYCODE_WAKEUP; wm dismiss-keyguard; am start -n {package}/{activity}'
  const weeklyPlanWeekdays = ['周一', '周二', '周三', '周四', '周五', '周六', '周日']
  const adb = ref('')
  const device_profile = ref(null)
  const configPatchError = ref('')
  const config_saving = ref(false)
  const configLoading = ref(false)
  let savedConfig = null
  const drone_count_limit = ref(100)
  const drone_room = ref('')
  const right_side_room_order = ref(['contact', 'train', 'recycle'])

  function swap_right_side_facilities(source, target) {
    const order = [...right_side_room_order.value]
    const from = order.indexOf(source)
    const to = order.indexOf(target)
    if (from < 0 || to < 0 || from === to) return
    ;[order[from], order[to]] = [order[to], order[from]]
    right_side_room_order.value = order
  }
  const drone_interval = ref(4)
  const enable_party = ref(true)
  const clue_message_board_enable = ref(true)
  const leifeng_mode = ref(true)
  const free_blacklist = ref([])
  const maa_adb_path = ref('')
  const maa_enable = ref(false)
  const stage_plan_enable = ref(true)
  const stage_plan_runner = ref('maa')
  const maa_mall_enable = ref(true)
  const maa_mall_mode = ref('mower')
  const clue_credit_on_demand = ref(true)
  const credit_shop_by_value = ref(true)
  const credit_shop_value_threshold = ref(0.045)
  const maa_path = ref('')
  const maa_mirrorchyan_token = ref('')
  const maa_update_channel = ref('stable')
  const maa_auto_check_update = ref(false)
  const maa_auto_update = ref(false)
  const maa_resource_auto_check_update = ref(false)
  const maa_resource_auto_update = ref(false)
  const automatic_rescue_enable = ref(false)
  const maa_restore_theme_enable = ref(false)
  const maa_restore_theme = ref('')
  const medicine_expire_days = ref(0)
  const medicine_use_all_date = ref(null)
  const maa_report_to_yituliu = ref(false)
  const maa_yituliu_id = ref('')
  const maa_report_to_penguin = ref(false)
  const maa_penguin_id = ref('')
  const ap_fallback = ref(0)
  const maa_weekly_plan = ref([])
  const maa_weekly_plan_options = ref([])
  const maa_weekly_plan_active = ref('')
  const filterStageByAvailability = ref(true)
  const maa_weekly_plan_activity_fallbacks = ref({})
  const maa_weekly_plan_activity_switch_times = ref({})
  const maa_weekly_plan_activity_end_times = ref({})
  const maa_stage_inventory_enable = ref(false)
  const maa_stage_limit_rules = ref([])
  const maa_stage_ratio_rules = ref([])
  let weeklyBindingRevision
  const maa_rg_enable = ref(0)
  const maa_long_task_type = ref('rogue')
  const mail_enable = ref(false)
  const mail_attach_error_screenshot = ref(false)
  const account = ref('')
  const pass_code = ref('')
  const recipient = ref('')
  const timezone_offset = ref(0)
  const custom_smtp_server = ref({})
  const package_type = ref('official')
  const run_order_delay = ref(10)
  const run_order_network_adaptive = ref(false)
  const low_frame_rate_mode = ref(false)
  const performance_mode = ref('auto')
  const performance_effective_mode = ref('xhigh')
  const selection_poll_interval = ref(0.1)
  const selection_transition_timeout = ref(2.5)
  const start_automatically = ref(false)
  const maa_mall_buy = ref('')
  const maa_mall_blacklist = ref('')
  const shop_list = ref([])
  const item_list = ref([])
  let shopLoadRevision = 0
  let itemLoadRevision = 0
  const maa_gap = ref(3)
  const simulator = ref({ name: '', index: -1 })
  const resting_threshold = ref(50)
  const group_resting_thresholds = ref({})
  const version_update_resting_threshold = ref(80)
  const version_update_threshold_advance_hours = ref(12)
  const fia_threshold = ref(90)
  const rescue_threshold = ref(75)
  const favorite = ref([])
  const {
    workshop_settings,
    workshop_settings_generation,
    workshop_manual_settings,
    workshop_manual_settings_revision,
    workshop_preset_warning,
    load_workshop_config,
    apply_workshop_response
  } = createWorkshopState()
  const defaultDeerFodder = () => [
    {
      item_names: ['碳素', '碳素组', '家具零件_碳素组'],
      children_lower_limit: 20,
      self_upper_limit: 0
    }
  ]
  const workshop_deer_fodder = ref(defaultDeerFodder())
  const workshop_min_bonus = ref(80)
  const workshop_protect_t2_device_rock = ref(false)
  const workshop_t1_reserve = ref(100)
  const workshop_t2_reserve = ref(100)
  const fodder_operators = ref(['九色鹿'])
  const t5_operators = ref(['年'])
  const book_operators = ref(['司霆惊蛰'])
  const theme = ref('light')
  const tap_to_launch_game = ref({
    enable: false,
    mode: 'adb',
    x: 0,
    y: 0,
    command: defaultLaunchCommand
  })
  const exit_game_when_idle = ref(false)
  const return_home_when_idle = ref(false)
  const close_simulator_when_idle = ref(false)
  const maa_conn_preset = ref('General')
  const maa_touch_option = ref('maatouch')
  const maa_mall_ignore_blacklist_when_full = ref(false)
  const maa_mall_only_buy_discount = ref(false)
  const maa_mall_reserve_max_credit = ref(false)
  const maa_long_task_extra_windows = ref([])
  const maa_long_task_weekly_windows = ref(null)
  const maa_rg_sleep_min = ref('00:00')
  const maa_rg_sleep_max = ref('00:00')
  const maa_credit_fight = ref(true)
  const maa_depot_enable = ref(false)
  const depot_history_limit = ref(3000)
  const depot_history_keep = ref(0)
  const maa_rg_theme = ref('Mizuki')
  const maa_rcl_theme = ref('Tales')
  const rcl = ref({})
  const rogue = ref({})
  const event_rerun = ref({ enabled: false, use_sanity_potion: true })
  const garrison = ref({ mode: 'medals', match_limit: 1, target_wins: 3, run_id: '' })
  const sss = ref({ type: 1, ec: 1, scripts: [], run_id: '' })
  const paradox = ref({ scripts: [], run_id: '' })
  const copilot = ref({
    run_id: '',
    scripts: [],
    formation: false,
    formation_index: 0,
    use_sanity_potion: false,
    add_trust: false,
    ignore_requirements: false,
    support_unit_usage: 0,
    support_unit_name: '',
    user_additional: []
  })
  const screenshot = ref(1)
  const screenshot_archive_limit_mb = ref(5120)
  const screenshot_interval = ref(500)
  const mail_subject = ref('')
  const ai_type = ref('')
  const ai_key = ref('')
  const ai_custom_key = ref('')
  const ai_api_protocol = ref('auto')
  const ai_base_url = ref('')
  const ai_model = ref('')
  const ai_deepseek_model = ref('deepseek-flash')
  const ai_context_tokens = ref(256000)
  const ai_deepseek_context_tokens = ref(1000000)
  const skland_enable = ref(false)
  const skland_info = ref([])
  const recruit_enable = ref(true)
  const recruitment_permit = ref(30)
  const recruit_robot = ref(true)
  const recruit_auto_robot = ref(false)
  const recruit_auto_only5 = ref(true)
  const run_order_grandet_mode = ref({})
  const product_switching = ref({})
  const check_mail_enable = ref(true)
  const mail_skip_clear_read = ref(true)
  const event_sign_in_enable = ref(false)
  const report_enable = ref(true)
  const trust_rotation_enable = ref(false)
  const trust_rotation_prefer_low = ref(false)
  const trust_rotation_threshold = ref(100)
  const trust_rotation_interval = ref(24)
  const recruit_gap = ref(false)
  const recruit_auto_5 = ref('hand')
  const webview = ref({ scale: 1.0 })
  const runtime_platform = ref('')
  const manager_owned_device = ref(isRelayPage())
  const web_access_editable = ref(false)
  const manager_inherited_settings = ref([])
  const extra_settings_visible = ref(false)
  const shop_collect_enable = ref(true)
  const meeting_level = ref(3)
  const fix_mumu12_adb_disconnect = ref(false)
  const ra_timeout = ref(30)
  const sf_target = ref('结局A')
  const touch_method = ref('scrcpy')
  const free_room = ref(false)
  const dorm_isolation = ref([])
  const merge_interval = ref(10)
  const test_mood_calculation = ref(false)
  const group_rest_in_full_on_mood_gap = ref(true)
  const group_mood_gap_threshold_minutes = ref(null)
  const group_mood_gap_max_extra_wait_hours = ref(0)
  const group_mood_gap_exclusions = ref([])
  const fia_fool = ref(true)
  const assistant_follows_schedule = ref(false)
  const mastery_consecutive_skills = ref(false)
  const enable_crafting = ref(true)
  const enable_mastery = ref(true)
  const maa_growth_enable = ref(false)
  const save_mastery_screenshots = ref(false)
  const sign_in = ref({ enable: true })
  const droidcast = ref({})
  const mumu12IPC = ref(false)
  const visit_friend_enable = ref(true)
  const visit_friend_mode = ref('mower')
  const credit_fight = ref({})
  const custom_screenshot = ref({})
  const resource_update_enable = ref(false)
  const resource_update_auto_update = ref(false)
  const notification_level = ref('INFO')
  const waiting_scene = ref({})
  const waiting_scene_network_adaptive = ref(false)
  const awards = reactive(Object.fromEntries(awardFields.map((key) => [key, false])))
  const eventShopDefaults = () => ({
    enable: false,
    blacklist: ['数据增补条', '数据增补仪', '家具零件'],
    rerun_blacklist: [],
    switch_source: ''
  })
  const maa_event_shop = ref(eventShopDefaults())
  const syncingWeeklyPlan = ref(false)
  const skipNextWeeklyPlanSync = ref(false)
  let weeklyPlanSyncTimer = null
  let configSaveRequest = Promise.resolve()
  let weeklyPlanSaveRequest = Promise.resolve()
  const weeklyPlanError = shallowRef(null)
  const weeklyPlanSaving = ref(false)
  const weeklyPlanConflict = computed(() => weeklyPlanError.value?.response?.status === 409)
  let normalPlan
  const config_save_error = computed(() => {
    const error = weeklyPlanError.value
    if (!error && normalPlan?.save_failed) return '排班保存失败，请检查排班后重试'
    if (!error) return configPatchError.value
    return error.response?.data?.message || error.message || '周计划保存失败'
  })
  const autosave_paused = ref(false)

  async function load_shop() {
    const revision = ++shopLoadRevision
    const response = await axios.get(`${import.meta.env.VITE_HTTP_URL}/shop`)
    if (revision !== shopLoadRevision) return
    const mall_list = []
    for (const i of response.data) {
      mall_list.push({
        value: i,
        label: i
      })
    }
    shop_list.value = mall_list
  }

  async function load_item() {
    const revision = ++itemLoadRevision
    const { data } = await axios.get(`${import.meta.env.VITE_HTTP_URL}/item`, {
      params: { kind: 'workshop-materials' }
    })
    if (revision !== itemLoadRevision) return
    // 每个材料带上配方：产物、原料与数量、龙门币和产出数量，加工配置据此画出合成关系。
    // 较早的后端只返回名称和稀有度，这时不添加配方字段。
    item_list.value = data.map((option) => {
      if (typeof option === 'string') return { value: option, label: option }
      const item = { value: option.name, label: option.name, rarity: option.rarity }
      for (const key of ['item', 'costs', 'gold', 'count']) {
        if (option[key] !== undefined) item[key] = option[key]
      }
      return item
    })
  }

  function normalizeWeeklyPlan(rawPlan) {
    return weeklyPlanWeekdays.map((weekday, index) => {
      const item = Array.isArray(rawPlan) ? (rawPlan[index] ?? {}) : {}
      const stageValue = item.stage
      return {
        weekday,
        medicine: Number.isFinite(Number(item.medicine)) ? Number(item.medicine) : 0,
        sanity_threshold: Math.min(
          189,
          Math.max(
            0,
            Number.isFinite(Number(item.sanity_threshold)) ? Number(item.sanity_threshold) : 0
          )
        ),
        stage: Array.isArray(stageValue)
          ? stageValue.filter((value) => typeof value === 'string')
          : typeof stageValue === 'string'
            ? [stageValue]
            : []
      }
    })
  }

  function normalizeStageLimitRules(rawRules) {
    if (!Array.isArray(rawRules)) {
      return []
    }
    return rawRules
      .filter((rule) => rule && typeof rule.stage === 'string' && rule.stage.trim())
      .map((rule) => ({
        stage: rule.stage.trim(),
        operator: rule.operator === 'or' ? 'or' : 'and',
        enabled: rule.enabled !== false,
        items: (Array.isArray(rule.items) ? rule.items : [])
          .filter((item) => item && (item.item_id || item.item_name))
          .map((item) => ({
            item_id: String(item.item_id || item.item_name || '').trim(),
            item_name: String(item.item_name || item.item_id || '').trim(),
            limit: Math.max(0, Number.isFinite(Number(item.limit)) ? Number(item.limit) : 0)
          }))
      }))
  }

  function normalizeStageRatioRules(rawRules) {
    if (!Array.isArray(rawRules)) {
      return []
    }
    return rawRules.map((rule, index) => ({
      name: String(rule?.name || `比例规则 ${index + 1}`).trim(),
      ...(rule?.activity_binding === true ? { activity_binding: true } : {}),
      enabled: rule?.enabled !== false,
      members: (Array.isArray(rule?.members) ? rule.members : [])
        .filter((member) => member && member.stage && (member.item_id || member.item_name))
        .map((member) => ({
          stage: String(member.stage).trim(),
          item_id: String(member.item_id || member.item_name || '').trim(),
          item_name: String(member.item_name || member.item_id || '').trim(),
          ratio: Math.max(0, Number.isFinite(Number(member.ratio)) ? Number(member.ratio) : 0)
        }))
    }))
  }

  function normalizeTimestampMap(rawValue) {
    if (!rawValue || typeof rawValue !== 'object' || Array.isArray(rawValue)) {
      return {}
    }
    return Object.fromEntries(
      Object.entries(rawValue)
        .map(([key, value]) => [key, Number(value)])
        .filter(([, value]) => Number.isFinite(value) && value > 0)
    )
  }

  function buildWeeklyPlanInventoryConfig() {
    return {
      ...(weeklyBindingRevision ? { binding_revision: weeklyBindingRevision } : {}),
      enabled: maa_stage_inventory_enable.value,
      limit_rules: normalizeStageLimitRules(maa_stage_limit_rules.value),
      ratio_rules: normalizeStageRatioRules(maa_stage_ratio_rules.value)
    }
  }

  function applyWeeklyPlanInventoryConfig(rawConfig = {}) {
    // 版本跟随整份库存草稿。换日和资源更新只刷新建议，不能把旧草稿标成新版。
    weeklyBindingRevision = rawConfig.binding_revision
    maa_stage_inventory_enable.value = rawConfig.enabled === true
    maa_stage_limit_rules.value = normalizeStageLimitRules(rawConfig.limit_rules)
    maa_stage_ratio_rules.value = normalizeStageRatioRules(rawConfig.ratio_rules)
  }

  function applyWeeklyPlanMetadata(data = {}) {
    maa_weekly_plan_activity_fallbacks.value =
      data.activity_fallbacks && typeof data.activity_fallbacks === 'object'
        ? data.activity_fallbacks
        : {}
    maa_weekly_plan_activity_switch_times.value = normalizeTimestampMap(
      data.activity_fallback_switch_times
    )
    maa_weekly_plan_activity_end_times.value = normalizeTimestampMap(data.activity_plan_end_times)
  }

  async function refresh_weekly_plan_metadata() {
    const listResponse = await axios.get(`${import.meta.env.VITE_HTTP_URL}/weekly-plans`)
    maa_weekly_plan_options.value = Array.isArray(listResponse.data.plans)
      ? listResponse.data.plans
      : []
    applyWeeklyPlanMetadata(listResponse.data)
    return listResponse.data
  }

  async function load_weekly_plan_state() {
    const data = await refresh_weekly_plan_metadata()
    // 两次读取之间可能自动切换，避免把目标方案的库存套到原方案。
    if (!data.active || data.active === maa_weekly_plan_active.value) {
      applyWeeklyPlanInventoryConfig(data.inventory_config)
    }

    if (!maa_weekly_plan_active.value) {
      await update_weekly_plan_active('默认', normalizeWeeklyPlan(maa_weekly_plan.value))
    } else if (!maa_weekly_plan_options.value.includes(maa_weekly_plan_active.value)) {
      maa_weekly_plan_options.value = Array.from(
        new Set([...maa_weekly_plan_options.value, maa_weekly_plan_active.value])
      )
    }
  }

  async function postWeeklyPlan(activeKey, plan, createOnly = false) {
    await configSaveRequest.catch(() => {})
    const currentInventoryConfig = buildWeeklyPlanInventoryConfig()
    const payload = {
      active: activeKey,
      ...(maa_weekly_plan_active.value ? { source_plan: maa_weekly_plan_active.value } : {}),
      source_inventory_config: currentInventoryConfig
    }
    if (createOnly) payload.create_only = true
    if (plan !== undefined) {
      payload.plan = normalizeWeeklyPlan(plan)
      payload.inventory_config = currentInventoryConfig
    }
    return axios.post(`${import.meta.env.VITE_HTTP_URL}/weekly-plans/active`, payload)
  }

  async function update_weekly_plan_active(key, plan = undefined, { createOnly = false } = {}) {
    const activeKey = typeof key === 'string' ? key.trim() : ''
    if (!activeKey) {
      throw new Error('周计划方案不能为空')
    }

    await flushWeeklyPlanSaves({ retryFailed: true })
    syncingWeeklyPlan.value = true
    try {
      const response = await postWeeklyPlan(activeKey, plan, createOnly)
      maa_weekly_plan_active.value = response.data.active
      skipNextWeeklyPlanSync.value = true
      maa_weekly_plan.value = normalizeWeeklyPlan(response.data.plan)
      maa_weekly_plan_options.value = Array.from(
        new Set([...maa_weekly_plan_options.value, response.data.active])
      )
      applyWeeklyPlanInventoryConfig(response.data.inventory_config)
      applyWeeklyPlanMetadata(response.data)
      return response.data
    } finally {
      syncingWeeklyPlan.value = false
    }
  }

  function sync_active_weekly_plan() {
    if (!maa_weekly_plan_active.value) {
      return
    }
    // 同一方案的保存按编辑顺序提交。响应到达时用户可能又勾选了关卡，
    // 只有显式切换方案才用服务器返回的周计划和库存规则替换草稿。
    const active = maa_weekly_plan_active.value
    const plan = normalizeWeeklyPlan(maa_weekly_plan.value)
    weeklyPlanSaving.value = true
    const request = weeklyPlanSaveRequest
      .catch((error) => {
        // 方案已切换或活动绑定已清理，排队的编辑也属于旧版本。
        if (error.response?.status === 409) throw error
      })
      .then(async () => {
        if (active !== maa_weekly_plan_active.value) return
        const { data } = await postWeeklyPlan(active, plan)
        if (active === maa_weekly_plan_active.value) applyWeeklyPlanMetadata(data)
        return data
      })
    weeklyPlanSaveRequest = request
    // 只让最后一次保存更新提示，保留失败的请求供切换和退出前检查。
    function finish(error) {
      if (weeklyPlanSaveRequest !== request) return
      weeklyPlanSaving.value = false
      weeklyPlanError.value = error
    }
    request.then(() => finish(null), finish)
    return request
  }

  async function delete_weekly_plan(key) {
    const planKey = typeof key === 'string' ? key.trim() : ''
    if (!planKey) {
      throw new Error('周计划方案不能为空')
    }

    await flushWeeklyPlanSaves({ retryFailed: true })
    await configSaveRequest.catch(() => {})
    syncingWeeklyPlan.value = true
    try {
      const response = await axios.delete(
        `${import.meta.env.VITE_HTTP_URL}/weekly-plans/${encodeURIComponent(planKey)}`
      )
      maa_weekly_plan_active.value = response.data.active
      skipNextWeeklyPlanSync.value = true
      maa_weekly_plan.value = normalizeWeeklyPlan(response.data.plan)
      applyWeeklyPlanInventoryConfig(response.data.inventory_config)
      const listResponse = await axios.get(`${import.meta.env.VITE_HTTP_URL}/weekly-plans`)
      maa_weekly_plan_options.value = Array.isArray(listResponse.data.plans)
        ? listResponse.data.plans
        : []
      applyWeeklyPlanMetadata(listResponse.data)
      return response.data
    } finally {
      syncingWeeklyPlan.value = false
    }
  }

  async function update_weekly_plan_activity_fallback(target, switchTime = undefined) {
    const source = maa_weekly_plan_active.value
    if (!source) {
      throw new Error('请先选择周计划方案')
    }
    const payload = {
      source,
      target: typeof target === 'string' ? target.trim() : ''
    }
    if (switchTime !== undefined) {
      payload.switch_time = switchTime
    }
    const response = await axios.post(
      `${import.meta.env.VITE_HTTP_URL}/weekly-plans/activity-fallback`,
      payload
    )
    applyWeeklyPlanMetadata(response.data)
    return response.data
  }

  function normalizeLaunchConfig(config = {}) {
    const modeOptions = ['adb', 'tap', 'custom']
    const mode = modeOptions.includes(config.mode) ? config.mode : config.enable ? 'tap' : 'adb'
    return {
      enable: mode == 'tap',
      mode,
      x: config.x ?? 0,
      y: config.y ?? 0,
      command: config.command || defaultLaunchCommand
    }
  }

  async function load_config() {
    configLoading.value = true
    try {
      const response = await axios.get(`${import.meta.env.VITE_HTTP_URL}/conf`)
      device_profile.value = response.data.device ?? null
      runtime_platform.value = response.data.runtime_platform || ''
      manager_owned_device.value = response.data.manager_owned_device === true
      web_access_editable.value = response.data.web_access_editable === true
      manager_inherited_settings.value = Array.isArray(response.data.manager_inherited_settings)
        ? response.data.manager_inherited_settings.filter((key) => typeof key === 'string')
        : []
      extra_settings_visible.value = response.data.extra_settings_visible === true
      performance_mode.value = normalizePerformanceMode(
        response.data.performance_mode,
        response.data.low_frame_rate_mode
      )
      performance_effective_mode.value =
        response.data.performance_effective_mode ||
        (performance_mode.value === 'auto' ? 'xhigh' : performance_mode.value)
      const fallbackProfile = performanceProfile('auto')
      low_frame_rate_mode.value =
        response.data.low_frame_rate_mode ?? fallbackProfile.lowFrameRateMode
      selection_poll_interval.value =
        response.data.selection_poll_interval ?? fallbackProfile.selectionPollInterval
      selection_transition_timeout.value =
        response.data.selection_transition_timeout ?? fallbackProfile.selectionTransitionTimeout
      adb.value = response.data.adb
      drone_count_limit.value = response.data.drone_count_limit
      drone_room.value = response.data.drone_room
      drone_interval.value = response.data.drone_interval
      enable_party.value = response.data.enable_party != 0
      clue_message_board_enable.value = response.data.clue_message_board_enable ?? true
      leifeng_mode.value = response.data.leifeng_mode != 0
      free_blacklist.value =
        response.data.free_blacklist == '' ? [] : response.data.free_blacklist.split(',')
      maa_adb_path.value = response.data.maa_adb_path
      maa_enable.value = response.data.maa_enable != 0
      stage_plan_enable.value =
        response.data.stage_plan_enable !== undefined
          ? Boolean(response.data.stage_plan_enable)
          : response.data.maa_enable != 0
      stage_plan_runner.value = response.data.stage_plan_runner === 'mower' ? 'mower' : 'maa'
      maa_mall_enable.value =
        response.data.maa_mall_enable !== undefined
          ? Boolean(response.data.maa_mall_enable)
          : response.data.maa_enable != 0
      maa_mall_mode.value = 'mower'
      clue_credit_on_demand.value = true
      credit_shop_by_value.value = true
      credit_shop_value_threshold.value = response.data.credit_shop_value_threshold ?? 0.045
      maa_path.value = response.data.maa_path
      maa_mirrorchyan_token.value = response.data.maa_mirrorchyan_token || ''
      maa_update_channel.value = response.data.maa_update_channel === 'beta' ? 'beta' : 'stable'
      maa_auto_check_update.value = response.data.maa_auto_check_update ?? false
      maa_auto_update.value = response.data.maa_auto_update ?? false
      maa_resource_auto_check_update.value =
        response.data.maa_resource_auto_check_update ?? response.data.maa_auto_check_update ?? false
      maa_resource_auto_update.value = response.data.maa_resource_auto_update ?? false
      automatic_rescue_enable.value = response.data.automatic_rescue_enable ?? false
      maa_restore_theme_enable.value = response.data.maa_restore_theme_enable ?? false
      maa_restore_theme.value = response.data.maa_restore_theme ?? ''
      maa_rg_enable.value = response.data.maa_rg_enable == 1
      maa_long_task_type.value = response.data.maa_long_task_type
      medicine_expire_days.value = response.data.medicine_expire_days
      medicine_use_all_date.value = response.data.medicine_use_all_date ?? null
      maa_report_to_yituliu.value = response.data.maa_report_to_yituliu ?? false
      maa_yituliu_id.value = response.data.maa_yituliu_id ?? ''
      maa_report_to_penguin.value = response.data.maa_report_to_penguin ?? false
      maa_penguin_id.value = response.data.maa_penguin_id ?? ''
      ap_fallback.value = Number(response.data.ap_fallback) || 0
      maa_weekly_plan.value = normalizeWeeklyPlan(response.data.maa_weekly_plan)
      maa_weekly_plan_active.value = response.data.maa_weekly_plan_active || ''
      applyWeeklyPlanInventoryConfig({
        binding_revision: response.data.maa_stage_binding_revision,
        enabled: response.data.maa_stage_inventory_enable,
        limit_rules: response.data.maa_stage_limit_rules,
        ratio_rules: response.data.maa_stage_ratio_rules
      })
      mail_enable.value = response.data.mail_enable != 0
      mail_attach_error_screenshot.value = response.data.mail_attach_error_screenshot ?? false
      account.value = response.data.account
      pass_code.value = response.data.pass_code
      recipient.value = response.data.recipient
      timezone_offset.value = response.data.timezone_offset
      custom_smtp_server.value = response.data.custom_smtp_server
      package_type.value = response.data.package_type == 1 ? 'official' : 'bilibili'
      run_order_delay.value = response.data.run_order_delay ?? fallbackProfile.runOrderDelay
      run_order_network_adaptive.value = response.data.run_order_network_adaptive ?? false

      start_automatically.value = response.data.start_automatically
      maa_mall_buy.value =
        response.data.maa_mall_buy == '' ? [] : response.data.maa_mall_buy.split(',')
      maa_mall_blacklist.value =
        response.data.maa_mall_blacklist == '' ? [] : response.data.maa_mall_blacklist.split(',')
      maa_gap.value = response.data.maa_gap
      simulator.value = response.data.simulator
      resting_threshold.value = response.data.resting_threshold * 100
      group_resting_thresholds.value = { ...(response.data.group_resting_thresholds ?? {}) }
      version_update_resting_threshold.value =
        (response.data.version_update_resting_threshold ?? 0.8) * 100
      version_update_threshold_advance_hours.value =
        response.data.version_update_threshold_advance_hours ?? 12
      fia_threshold.value = response.data.fia_threshold * 100
      rescue_threshold.value = response.data.rescue_threshold * 100
      favorite.value = response.data.favorite == '' ? [] : response.data.favorite.split(',')
      theme.value = response.data.theme
      tap_to_launch_game.value = normalizeLaunchConfig(response.data.tap_to_launch_game)
      exit_game_when_idle.value = response.data.exit_game_when_idle
      return_home_when_idle.value = response.data.return_home_when_idle
      close_simulator_when_idle.value = response.data.close_simulator_when_idle
      maa_conn_preset.value = response.data.maa_conn_preset
      maa_touch_option.value = response.data.maa_touch_option
      maa_mall_ignore_blacklist_when_full.value = false
      maa_mall_only_buy_discount.value = false
      maa_mall_reserve_max_credit.value = false
      maa_long_task_extra_windows.value = response.data.maa_long_task_extra_windows ?? []
      maa_long_task_weekly_windows.value = response.data.maa_long_task_weekly_windows ?? null
      maa_rg_sleep_max.value = response.data.maa_rg_sleep_max
      maa_rg_sleep_min.value = response.data.maa_rg_sleep_min
      maa_credit_fight.value = response.data.maa_credit_fight
      maa_depot_enable.value = response.data.maa_depot_enable
      depot_history_limit.value = response.data.depot_history_limit ?? 3000
      depot_history_keep.value = response.data.depot_history_keep ?? 0
      maa_rg_theme.value = response.data.maa_rg_theme
      maa_rcl_theme.value = response.data.maa_rcl_theme
      rcl.value = response.data.rcl
      rogue.value = response.data.rogue
      event_rerun.value = {
        enabled: response.data.event_rerun?.enabled ?? false,
        use_sanity_potion: response.data.event_rerun?.use_sanity_potion ?? true
      }
      garrison.value = {
        mode: 'medals',
        match_limit: 1,
        target_wins: 3,
        run_id: '',
        ...response.data.garrison
      }
      sss.value = { scripts: [], run_id: '', ...response.data.sss }
      paradox.value = { scripts: [], run_id: '', ...(response.data.paradox ?? {}) }
      copilot.value = {
        run_id: '',
        scripts: [],
        formation: false,
        formation_index: 0,
        use_sanity_potion: false,
        add_trust: false,
        ignore_requirements: false,
        support_unit_usage: 0,
        support_unit_name: '',
        user_additional: [],
        ...(response.data.copilot ?? {})
      }
      screenshot.value = response.data.screenshot
      screenshot_archive_limit_mb.value = response.data.screenshot_archive_limit_mb ?? 5120
      screenshot_interval.value =
        response.data.screenshot_interval ?? fallbackProfile.screenshotInterval
      mail_subject.value = response.data.mail_subject
      skland_enable.value = response.data.skland_enable != 0
      ai_key.value = response.data.ai_key
      ai_custom_key.value = response.data.ai_custom_key || ''
      ai_type.value = response.data.ai_type
      ai_api_protocol.value = response.data.ai_api_protocol ?? 'auto'
      ai_base_url.value = response.data.ai_base_url || ''
      ai_model.value = response.data.ai_model || ''
      ai_deepseek_model.value = response.data.ai_deepseek_model ?? 'deepseek-flash'
      ai_context_tokens.value = response.data.ai_context_tokens ?? 256000
      ai_deepseek_context_tokens.value = response.data.ai_deepseek_context_tokens ?? 1000000
      skland_info.value = response.data.skland_info
      recruit_enable.value = response.data.recruit_enable
      recruitment_permit.value = response.data.recruitment_permit
      recruit_robot.value = response.data.recruit_robot
      recruit_auto_robot.value = response.data.recruit_auto_robot ?? false
      recruit_auto_only5.value = response.data.recruit_auto_only5
      run_order_grandet_mode.value = {
        enable: false,
        buffer_time: fallbackProfile.grandetBufferTime,
        back_to_index: false,
        ...(response.data.run_order_grandet_mode || {})
      }
      product_switching.value = {
        enable: false,
        max_drones_per_switch: 0,
        grandet_mode: true,
        use_drones_when_leaving_orirock: true,
        direct_when_drones_insufficient: false,
        drone_loss_seconds: 30,
        waiting_seconds: 2,
        ...(response.data.product_switching || {})
      }
      check_mail_enable.value = response.data.check_mail_enable
      mail_skip_clear_read.value = response.data.mail_skip_clear_read ?? true
      event_sign_in_enable.value = response.data.event_sign_in_enable ?? false
      report_enable.value = response.data.report_enable
      trust_rotation_enable.value = response.data.trust_rotation_enable ?? false
      trust_rotation_prefer_low.value = response.data.trust_rotation_prefer_low ?? false
      trust_rotation_threshold.value = response.data.trust_rotation_threshold ?? 100
      trust_rotation_interval.value = response.data.trust_rotation_interval ?? 24
      recruit_gap.value = response.data.recruit_gap
      recruit_auto_5.value = response.data.recruit_auto_5
      webview.value = response.data.webview
      shop_collect_enable.value = response.data.shop_collect_enable
      meeting_level.value = response.data.meeting_level
      fix_mumu12_adb_disconnect.value = response.data.fix_mumu12_adb_disconnect
      ra_timeout.value = response.data.reclamation_algorithm.timeout
      sf_target.value = response.data.secret_front.target
      touch_method.value = response.data.touch_method
      free_room.value = response.data.free_room
      dorm_isolation.value = response.data.dorm_isolation ?? []
      merge_interval.value = response.data.merge_interval
      test_mood_calculation.value = response.data.test_mood_calculation ?? false
      group_rest_in_full_on_mood_gap.value = response.data.group_rest_in_full_on_mood_gap ?? true
      group_mood_gap_threshold_minutes.value =
        response.data.group_mood_gap_threshold_minutes ?? null
      group_mood_gap_max_extra_wait_hours.value =
        response.data.group_mood_gap_max_extra_wait_hours ?? 0
      group_mood_gap_exclusions.value = [...(response.data.group_mood_gap_exclusions ?? [])]
      fia_fool.value = response.data.fia_fool
      assistant_follows_schedule.value = response.data.assistant_follows_schedule
      mastery_consecutive_skills.value = response.data.mastery_consecutive_skills ?? false
      enable_crafting.value = response.data.enable_crafting ?? response.data.enable_mastery ?? true
      enable_mastery.value = response.data.enable_mastery ?? true
      maa_growth_enable.value = response.data.maa_growth_enable ?? false
      save_mastery_screenshots.value = response.data.save_mastery_screenshots ?? false
      right_side_room_order.value =
        response.data.right_side_room_order ??
        (response.data.swap_contact_train
          ? ['train', 'contact', 'recycle']
          : ['contact', 'train', 'recycle'])
      sign_in.value = response.data.sign_in
      droidcast.value = response.data.droidcast
      mumu12IPC.value = response.data.mumu12IPC
      visit_friend_enable.value = response.data.visit_friend_enable ?? true
      visit_friend_mode.value = 'mower'
      credit_fight.value = response.data.credit_fight
      custom_screenshot.value = response.data.custom_screenshot
      load_workshop_config(response.data)
      workshop_deer_fodder.value = response.data.workshop_deer_fodder ?? defaultDeerFodder()
      workshop_min_bonus.value = response.data.workshop_min_bonus ?? 80
      workshop_protect_t2_device_rock.value = response.data.workshop_protect_t2_device_rock ?? false
      workshop_t1_reserve.value = response.data.workshop_t1_reserve ?? 100
      workshop_t2_reserve.value = response.data.workshop_t2_reserve ?? 100
      fodder_operators.value = response.data.fodder_operators || ['九色鹿']
      t5_operators.value = response.data.t5_operators || ['年']
      book_operators.value = response.data.book_operators || ['司霆惊蛰']
      resource_update_enable.value = response.data.resource_update?.enable ?? false
      resource_update_auto_update.value = response.data.resource_update?.auto_update ?? false
      notification_level.value = response.data.notification_level
      waiting_scene.value = response.data.waiting_scene
      waiting_scene_network_adaptive.value = response.data.waiting_scene_network_adaptive ?? false
      for (const key of awardFields) awards[key] = response.data[key] === true
      maa_event_shop.value = { ...eventShopDefaults(), ...(response.data.maa_event_shop ?? {}) }
      if (weeklyPlanError.value && !weeklyPlanSaving.value) {
        weeklyPlanError.value = null
        weeklyPlanSaveRequest = Promise.resolve()
      }
      await load_weekly_plan_state()
      savedConfig = configSnapshot(build_config())
      configPatchError.value = ''
    } finally {
      configLoading.value = false
    }
  }

  function build_config() {
    return {
      account: account.value,
      adb: adb.value,
      ...(device_profile.value ? { device: device_profile.value } : {}),
      drone_count_limit: drone_count_limit.value,
      drone_room: drone_room.value,
      right_side_room_order: [...right_side_room_order.value],
      drone_interval: drone_interval.value,
      enable_party: enable_party.value ? 1 : 0,
      clue_message_board_enable: clue_message_board_enable.value,
      leifeng_mode: leifeng_mode.value ? 1 : 0,
      free_blacklist: free_blacklist.value.join(','),
      maa_adb_path: maa_adb_path.value,
      maa_enable: stage_plan_enable.value && stage_plan_runner.value === 'maa' ? 1 : 0,
      stage_plan_enable: stage_plan_enable.value,
      stage_plan_runner: stage_plan_runner.value,
      maa_mall_enable: maa_mall_enable.value,
      maa_mall_mode: 'mower',
      clue_credit_on_demand: true,
      credit_shop_by_value: true,
      credit_shop_value_threshold: credit_shop_value_threshold.value,
      maa_path: maa_path.value,
      maa_mirrorchyan_token: maa_mirrorchyan_token.value,
      maa_update_channel: maa_update_channel.value,
      maa_auto_check_update: maa_auto_check_update.value,
      maa_auto_update: maa_auto_update.value,
      maa_resource_auto_check_update: maa_resource_auto_check_update.value,
      maa_resource_auto_update: maa_resource_auto_update.value,
      automatic_rescue_enable: automatic_rescue_enable.value,
      maa_restore_theme_enable: maa_restore_theme_enable.value,
      maa_restore_theme: maa_restore_theme.value,
      maa_rg_enable: maa_rg_enable.value ? 1 : 0,
      maa_long_task_type: maa_long_task_type.value,
      medicine_expire_days: medicine_expire_days.value,
      medicine_use_all_date: medicine_use_all_date.value,
      maa_report_to_yituliu: maa_report_to_yituliu.value,
      maa_yituliu_id: maa_yituliu_id.value,
      maa_report_to_penguin: maa_report_to_penguin.value,
      maa_penguin_id: maa_penguin_id.value,
      ap_fallback: ap_fallback.value,
      maa_weekly_plan_active: maa_weekly_plan_active.value,
      maa_stage_inventory_enable: maa_stage_inventory_enable.value,
      maa_stage_limit_rules: normalizeStageLimitRules(maa_stage_limit_rules.value),
      maa_stage_ratio_rules: normalizeStageRatioRules(maa_stage_ratio_rules.value),
      mail_enable: mail_enable.value ? 1 : 0,
      mail_attach_error_screenshot: mail_attach_error_screenshot.value,
      package_type: package_type.value == 'official' ? 1 : 2,
      pass_code: pass_code.value,
      recipient: recipient.value,
      timezone_offset: timezone_offset.value,
      custom_smtp_server: custom_smtp_server.value,
      run_order_delay: run_order_delay.value,
      run_order_network_adaptive: run_order_network_adaptive.value,
      low_frame_rate_mode: performanceProfile(performance_mode.value).lowFrameRateMode,
      performance_mode: performance_mode.value,
      selection_poll_interval: selection_poll_interval.value,
      selection_transition_timeout: selection_transition_timeout.value,
      start_automatically: start_automatically.value,
      maa_mall_buy: maa_mall_buy.value.join(','),
      maa_mall_blacklist: maa_mall_blacklist.value.join(','),
      maa_gap: maa_gap.value,
      simulator: simulator.value,
      ...(runtime_platform.value === 'android' ? {} : { theme: theme.value }),
      resting_threshold: resting_threshold.value / 100,
      group_resting_thresholds: { ...group_resting_thresholds.value },
      version_update_resting_threshold: version_update_resting_threshold.value / 100,
      version_update_threshold_advance_hours: version_update_threshold_advance_hours.value,
      fia_threshold: fia_threshold.value / 100,
      rescue_threshold: rescue_threshold.value / 100,
      favorite: favorite.value.join(','),
      tap_to_launch_game: {
        enable: tap_to_launch_game.value.mode == 'tap',
        mode: tap_to_launch_game.value.mode,
        x: tap_to_launch_game.value.x,
        y: tap_to_launch_game.value.y,
        command: tap_to_launch_game.value.command || defaultLaunchCommand
      },
      // Android edits these original Mower options in its native settings.
      // Hidden WebUI drafts must not overwrite a newer native selection.
      ...(runtime_platform.value === 'android'
        ? {}
        : {
            exit_game_when_idle: exit_game_when_idle.value,
            return_home_when_idle: return_home_when_idle.value,
            close_simulator_when_idle: close_simulator_when_idle.value
          }),
      maa_conn_preset: maa_conn_preset.value,
      maa_touch_option: maa_touch_option.value,
      maa_mall_ignore_blacklist_when_full: false,
      maa_mall_only_buy_discount: false,
      maa_mall_reserve_max_credit: false,
      maa_long_task_extra_windows: maa_long_task_extra_windows.value,
      maa_long_task_weekly_windows: maa_long_task_weekly_windows.value,
      maa_rg_sleep_max: maa_rg_sleep_max.value,
      maa_rg_sleep_min: maa_rg_sleep_min.value,
      maa_credit_fight: maa_credit_fight.value,
      maa_depot_enable: maa_depot_enable.value,
      depot_history_limit: depot_history_limit.value,
      depot_history_keep: depot_history_keep.value,
      maa_rg_theme: maa_rg_theme.value,
      maa_rcl_theme: maa_rcl_theme.value,
      rcl: rcl.value,
      rogue: rogue.value,
      event_rerun: event_rerun.value,
      garrison: garrison.value,
      sss: sss.value,
      copilot: copilot.value,
      paradox: paradox.value,
      ...(runtime_platform.value === 'android' ? {} : { screenshot: screenshot.value }),
      screenshot_archive_limit_mb: screenshot_archive_limit_mb.value,
      screenshot_interval: screenshot_interval.value,
      mail_subject: mail_subject.value,
      skland_enable: skland_enable.value,
      ai_type: ai_type.value,
      ai_key: ai_key.value,
      ai_custom_key: ai_custom_key.value,
      ai_api_protocol: ai_api_protocol.value,
      ai_base_url: ai_base_url.value,
      ai_model: ai_model.value,
      ai_deepseek_model: ai_deepseek_model.value,
      ai_context_tokens: ai_context_tokens.value,
      ai_deepseek_context_tokens: ai_deepseek_context_tokens.value,
      skland_info: skland_info.value,
      recruit_enable: recruit_enable.value,
      recruitment_permit: recruitment_permit.value,
      recruit_robot: recruit_robot.value,
      recruit_auto_robot: recruit_auto_robot.value,
      recruit_auto_only5: recruit_auto_only5.value,
      run_order_grandet_mode: run_order_grandet_mode.value,
      product_switching: product_switching.value,
      check_mail_enable: check_mail_enable.value,
      mail_skip_clear_read: mail_skip_clear_read.value,
      event_sign_in_enable: event_sign_in_enable.value,
      report_enable: report_enable.value,
      trust_rotation_enable: trust_rotation_enable.value,
      trust_rotation_prefer_low: trust_rotation_prefer_low.value,
      trust_rotation_threshold: trust_rotation_threshold.value,
      trust_rotation_interval: trust_rotation_interval.value,
      recruit_gap: recruit_gap.value,
      recruit_auto_5: recruit_auto_5.value,
      webview: webview.value,
      shop_collect_enable: shop_collect_enable.value ? 1 : 0,
      meeting_level: meeting_level.value,
      fix_mumu12_adb_disconnect: fix_mumu12_adb_disconnect.value,
      reclamation_algorithm: {
        timeout: ra_timeout.value
      },
      secret_front: {
        target: sf_target.value
      },
      touch_method: touch_method.value,
      free_room: free_room.value,
      dorm_isolation: dorm_isolation.value,
      merge_interval: merge_interval.value,
      test_mood_calculation: test_mood_calculation.value,
      group_rest_in_full_on_mood_gap: group_rest_in_full_on_mood_gap.value,
      group_mood_gap_threshold_minutes: group_mood_gap_threshold_minutes.value,
      group_mood_gap_max_extra_wait_hours: group_mood_gap_max_extra_wait_hours.value,
      group_mood_gap_exclusions: [...group_mood_gap_exclusions.value],
      fia_fool: fia_fool.value,
      assistant_follows_schedule: assistant_follows_schedule.value,
      mastery_consecutive_skills: mastery_consecutive_skills.value,
      enable_crafting: enable_crafting.value,
      enable_mastery: enable_mastery.value,
      maa_growth_enable: maa_growth_enable.value,
      save_mastery_screenshots: save_mastery_screenshots.value,
      sign_in: sign_in.value,
      droidcast: droidcast.value,
      mumu12IPC: mumu12IPC.value,
      visit_friend_enable: visit_friend_enable.value,
      visit_friend_mode: 'mower',
      credit_fight: credit_fight.value,
      custom_screenshot: custom_screenshot.value,
      workshop_manual_settings: workshop_manual_settings.value,
      workshop_manual_settings_revision: workshop_manual_settings_revision.value,
      workshop_deer_fodder: workshop_deer_fodder.value,
      workshop_min_bonus: workshop_min_bonus.value,
      workshop_protect_t2_device_rock: workshop_protect_t2_device_rock.value,
      workshop_t1_reserve: workshop_t1_reserve.value,
      workshop_t2_reserve: workshop_t2_reserve.value,
      fodder_operators: fodder_operators.value,
      t5_operators: t5_operators.value,
      book_operators: book_operators.value,
      resource_update: {
        enable: resource_update_enable.value,
        auto_update: resource_update_auto_update.value
      },
      notification_level: notification_level.value,
      waiting_scene: waiting_scene.value,
      waiting_scene_network_adaptive: waiting_scene_network_adaptive.value,
      ...awards,
      maa_event_shop: maa_event_shop.value
    }
  }

  function build_advanced_settings() {
    return {
      product_switching: product_switching.value,
      drone_room: drone_room.value,
      drone_count_limit: drone_count_limit.value,
      drone_interval: drone_interval.value,
      resting_threshold: resting_threshold.value / 100,
      group_resting_thresholds: { ...group_resting_thresholds.value },
      version_update_resting_threshold: version_update_resting_threshold.value / 100,
      version_update_threshold_advance_hours: version_update_threshold_advance_hours.value,
      free_room: free_room.value,
      dorm_isolation: dorm_isolation.value,
      merge_interval: merge_interval.value,
      test_mood_calculation: test_mood_calculation.value,
      group_rest_in_full_on_mood_gap: group_rest_in_full_on_mood_gap.value,
      group_mood_gap_threshold_minutes: group_mood_gap_threshold_minutes.value,
      group_mood_gap_max_extra_wait_hours: group_mood_gap_max_extra_wait_hours.value,
      group_mood_gap_exclusions: [...group_mood_gap_exclusions.value],
      fia_fool: fia_fool.value,
      assistant_follows_schedule: assistant_follows_schedule.value,
      fia_threshold: fia_threshold.value / 100,
      rescue_threshold: rescue_threshold.value / 100,
      favorite: Array.isArray(favorite.value) ? favorite.value.join(',') : favorite.value
    }
  }

  const loaded = inject('loaded')
  watch(
    maa_weekly_plan,
    () => {
      if (skipNextWeeklyPlanSync.value) {
        skipNextWeeklyPlanSync.value = false
        return
      }
      if (
        !loaded.value ||
        configLoading.value ||
        autosave_paused.value ||
        syncingWeeklyPlan.value ||
        !maa_weekly_plan_active.value
      ) {
        return
      }
      if (weeklyPlanSyncTimer) {
        clearTimeout(weeklyPlanSyncTimer)
      }
      weeklyPlanSyncTimer = setTimeout(() => {
        weeklyPlanSyncTimer = null
        sync_active_weekly_plan()
      }, 250)
    },
    { deep: true }
  )
  function select_screenshot_backend(backend) {
    if (!device_profile.value) return
    device_profile.value = editDeviceDraft(device_profile.value, 'screenshot_backend', backend)
  }

  function select_touch_backend(backend) {
    if (!device_profile.value) return
    device_profile.value = editDeviceDraft(device_profile.value, 'touch_backend', backend)
  }

  function applyDeviceResponse(data, submitted) {
    const fields = {
      device: device_profile,
      simulator,
      adb,
      maa_adb_path,
      touch_method,
      droidcast,
      mumu12IPC,
      custom_screenshot
    }
    for (const [key, target] of Object.entries(fields)) {
      if (data[key] === undefined) continue
      target.value = reconcileConfig(target.value, submitted[key], data[key])
      savedConfig[key] = configSnapshot(data[key])
    }
    if (data.package_type !== undefined) {
      const current = package_type.value === 'official' ? 1 : 2
      const accepted = reconcileConfig(current, submitted.package_type, data.package_type)
      package_type.value = accepted === 1 ? 'official' : 'bilibili'
      savedConfig.package_type = data.package_type
    }
  }

  function bind_plan_store(plan) {
    normalPlan = plan
    plan.set_advanced_settings_source(build_advanced_settings)
    // 排班请求失败时暂存关联的配置。用户重试或继续编辑并保存成功后再补交。
    watch(
      () => plan.save_failed,
      (failed) => {
        if (!failed && !plan.save_conflict) save_config().catch(() => {})
      }
    )
  }

  function save_config(deviceConfirmation = null) {
    // JSON traversal collects nested watchEffect dependencies before the promise.
    // Serialize the latest draft and revision
    // when this queued request starts so older replies cannot erase new typing.
    JSON.stringify(build_config())
    configSaveRequest = configSaveRequest
      .catch(() => {})
      .then(async () => {
        if (normalPlan) {
          // 换位和一键替换会同时改动排班与配置。冲突草稿的字段不能混入下次普通设置保存。
          const fields = [...Object.keys(build_advanced_settings()), 'free_blacklist']
          const draft = build_config()
          if (
            fields.some((key) => JSON.stringify(savedConfig?.[key]) !== JSON.stringify(draft[key]))
          ) {
            try {
              return await normalPlan.with_plan_revision((revision) =>
                sendConfig(deviceConfirmation, revision)
              )
            } catch (error) {
              if (!normalPlan.save_conflict && !normalPlan.save_failed) throw error
              return sendConfig(deviceConfirmation, undefined, fields)
            }
          }
        }
        return sendConfig(deviceConfirmation)
      })
    return configSaveRequest
  }

  async function sendConfig(deviceConfirmation, revision, excluded = []) {
    const submitted = configSnapshot(build_config())
    for (const key of excluded) submitted[key] = savedConfig?.[key]
    const payload = configPatch(savedConfig ?? {}, submitted)
    if (
      deviceConfirmation &&
      submitted.device?.last_serial === deviceConfirmation.serial &&
      submitted.device?.game_package === deviceConfirmation.game_package
    ) {
      // Explicit preflight confirmation must survive an earlier autosave
      // consuming the serial delta or an unchanged default package value.
      payload.device = {
        ...payload.device,
        game_package: deviceConfirmation.game_package,
        game_package_confirmed: true
      }
    }
    if (!Object.keys(payload).length) return
    if ('workshop_manual_settings' in payload) {
      payload.workshop_manual_settings_revision = workshop_manual_settings_revision.value
    }
    if (
      ['maa_stage_inventory_enable', 'maa_stage_limit_rules', 'maa_stage_ratio_rules'].some(
        (key) => key in payload
      )
    ) {
      // Inventory edits belong to the plan shown when this draft is saved.
      payload.maa_weekly_plan_active = submitted.maa_weekly_plan_active
      if ('maa_stage_ratio_rules' in payload && weeklyBindingRevision) {
        payload.maa_stage_binding_revision = weeklyBindingRevision
      }
    }
    config_saving.value = true
    try {
      const url = `${import.meta.env.VITE_HTTP_URL}/conf`
      const response = revision
        ? await axios.patch(url, payload, { params: { plan_revision: revision } })
        : await axios.patch(url, payload)
      savedConfig = submitted
      applyDeviceResponse(response.data, submitted)
      apply_workshop_response(response.data, payload.workshop_manual_settings)
      savedConfig.workshop_manual_settings_revision = workshop_manual_settings_revision.value
      if (payload.workshop_manual_settings && response.data.workshop_manual_settings) {
        savedConfig.workshop_manual_settings = configSnapshot(
          response.data.workshop_manual_settings
        )
      }
      configPatchError.value = ''
      return response
    } catch (error) {
      if (error.response?.data?.error === 'plan_changed') throw error
      const detail = error.response?.data?.message || error.response?.data?.error
      configPatchError.value = typeof detail === 'string' ? detail : error.message || '配置保存失败'
      throw error
    } finally {
      config_saving.value = false
    }
  }

  function save_web_access({ port, token }) {
    if (!web_access_editable.value) {
      return Promise.reject(new Error('请通过启动此实例的管理器修改端口和 Token'))
    }
    if (!Number.isInteger(port) || port < 0 || port > 65535 || typeof token !== 'string') {
      return Promise.reject(new Error('端口必须是 0 到 65535 之间的整数'))
    }
    configSaveRequest = configSaveRequest
      .catch(() => {})
      .then(async () => {
        config_saving.value = true
        try {
          const response = await axios.patch(`${import.meta.env.VITE_HTTP_URL}/conf`, {
            webview: { port, token }
          })
          savedConfig ??= configSnapshot(build_config())
          savedConfig.webview = { ...savedConfig.webview, port, token }
          webview.value = { ...webview.value, port, token }
          return response
        } finally {
          config_saving.value = false
        }
      })
    return configSaveRequest
  }

  function retry_config_save() {
    if (!weeklyPlanError.value && normalPlan?.save_failed) {
      return normalPlan.save_plan().then(flush_config_saves)
    }
    return weeklyPlanError.value ? flushWeeklyPlanSaves({ retryFailed: true }) : save_config()
  }

  async function flushWeeklyPlanSaves({ retryFailed = false } = {}) {
    // 用户主动重试或再次操作方案时才补交失败的草稿，普通等待不自动重试。
    if (
      retryFailed &&
      weeklyPlanError.value &&
      !weeklyPlanConflict.value &&
      !weeklyPlanSaving.value &&
      !weeklyPlanSyncTimer
    ) {
      sync_active_weekly_plan()
    }
    let pending
    do {
      if (weeklyPlanSyncTimer) {
        clearTimeout(weeklyPlanSyncTimer)
        weeklyPlanSyncTimer = null
        sync_active_weekly_plan()
      }
      pending = weeklyPlanSaveRequest
      await pending
    } while (weeklyPlanSyncTimer || pending !== weeklyPlanSaveRequest)
  }

  async function flush_config_saves() {
    await flushWeeklyPlanSaves()
    let pending
    do {
      pending = configSaveRequest
      await pending
    } while (pending !== configSaveRequest)
  }

  watchEffect(() => {
    if (loaded.value && !autosave_paused.value && !configLoading.value) {
      if (savedConfig === null) savedConfig = configSnapshot(build_config())
      save_config().catch(() => {})
    }
  })

  return {
    device_profile,
    select_screenshot_backend,
    select_touch_backend,
    config_save_error,
    config_saving: computed(() => config_saving.value || weeklyPlanSaving.value),
    weekly_plan_conflict: weeklyPlanConflict,
    retry_config_save,
    autosave_paused,
    flush_config_saves,
    bind_plan_store,
    adb,
    load_config,
    save_config,
    save_web_access,
    drone_count_limit,
    drone_room,
    right_side_room_order,
    swap_right_side_facilities,
    drone_interval,
    enable_party,
    clue_message_board_enable,
    leifeng_mode,
    free_blacklist,
    maa_adb_path,
    maa_enable,
    stage_plan_enable,
    stage_plan_runner,
    maa_mall_enable,
    maa_mall_mode,
    clue_credit_on_demand,
    credit_shop_by_value,
    credit_shop_value_threshold,
    maa_path,
    maa_mirrorchyan_token,
    maa_update_channel,
    maa_auto_check_update,
    maa_auto_update,
    maa_resource_auto_check_update,
    maa_resource_auto_update,
    automatic_rescue_enable,
    maa_restore_theme_enable,
    maa_restore_theme,
    maa_rg_enable,
    maa_long_task_type,
    medicine_expire_days,
    medicine_use_all_date,
    maa_report_to_yituliu,
    maa_yituliu_id,
    maa_report_to_penguin,
    maa_penguin_id,
    ap_fallback,
    maa_weekly_plan,
    maa_weekly_plan_options,
    filterStageByAvailability,
    maa_weekly_plan_active,
    maa_weekly_plan_activity_fallbacks,
    maa_weekly_plan_activity_switch_times,
    maa_weekly_plan_activity_end_times,
    maa_stage_inventory_enable,
    maa_stage_limit_rules,
    maa_stage_ratio_rules,
    mail_enable,
    mail_attach_error_screenshot,
    account,
    pass_code,
    recipient,
    timezone_offset,
    custom_smtp_server,
    package_type,
    run_order_delay,
    run_order_network_adaptive,
    low_frame_rate_mode,
    performance_mode,
    performance_effective_mode,
    selection_poll_interval,
    selection_transition_timeout,
    start_automatically,
    maa_mall_buy,
    maa_mall_blacklist,
    load_shop,
    shop_list,
    load_item,
    item_list,
    maa_gap,
    build_config,
    build_advanced_settings,
    defaultLaunchCommand,
    simulator,
    resting_threshold,
    group_resting_thresholds,
    version_update_resting_threshold,
    version_update_threshold_advance_hours,
    fia_threshold,
    rescue_threshold,
    favorite,
    workshop_settings,
    workshop_settings_generation,
    workshop_manual_settings,
    workshop_manual_settings_revision,
    workshop_preset_warning,
    apply_workshop_response,
    workshop_deer_fodder,
    workshop_min_bonus,
    workshop_protect_t2_device_rock,
    workshop_t1_reserve,
    workshop_t2_reserve,
    fodder_operators,
    t5_operators,
    book_operators,
    theme,
    tap_to_launch_game,
    exit_game_when_idle,
    return_home_when_idle,
    close_simulator_when_idle,
    maa_conn_preset,
    maa_touch_option,
    maa_mall_ignore_blacklist_when_full,
    maa_mall_only_buy_discount,
    maa_mall_reserve_max_credit,
    maa_long_task_extra_windows,
    maa_long_task_weekly_windows,
    maa_rg_sleep_min,
    maa_rg_sleep_max,
    maa_credit_fight,
    maa_depot_enable,
    depot_history_limit,
    depot_history_keep,
    maa_rg_theme,
    maa_rcl_theme,
    rcl,
    rogue,
    event_rerun,
    garrison,
    sss,
    copilot,
    paradox,
    screenshot,
    screenshot_archive_limit_mb,
    screenshot_interval,
    mail_subject,
    recruit_enable,
    recruitment_permit,
    recruit_robot,
    recruit_auto_robot,
    recruit_auto_only5,
    skland_enable,
    ai_type,
    ai_key,
    ai_custom_key,
    ai_api_protocol,
    ai_base_url,
    ai_model,
    ai_deepseek_model,
    ai_context_tokens,
    ai_deepseek_context_tokens,
    skland_info,
    run_order_grandet_mode,
    product_switching,
    check_mail_enable,
    mail_skip_clear_read,
    event_sign_in_enable,
    report_enable,
    trust_rotation_enable,
    trust_rotation_prefer_low,
    trust_rotation_threshold,
    trust_rotation_interval,
    recruit_gap,
    recruit_auto_5,
    webview,
    runtime_platform,
    manager_owned_device,
    web_access_editable,
    manager_inherited_settings,
    extra_settings_visible,
    shop_collect_enable,
    meeting_level,
    fix_mumu12_adb_disconnect,
    ra_timeout,
    sf_target,
    touch_method,
    free_room,
    dorm_isolation,
    merge_interval,
    test_mood_calculation,
    group_rest_in_full_on_mood_gap,
    group_mood_gap_threshold_minutes,
    group_mood_gap_max_extra_wait_hours,
    group_mood_gap_exclusions,
    fia_fool,
    assistant_follows_schedule,
    mastery_consecutive_skills,
    enable_crafting,
    enable_mastery,
    maa_growth_enable,
    save_mastery_screenshots,
    sign_in,
    droidcast,
    mumu12IPC,
    visit_friend_enable,
    visit_friend_mode,
    credit_fight,
    custom_screenshot,
    resource_update_enable,
    resource_update_auto_update,
    notification_level,
    waiting_scene,
    waiting_scene_network_adaptive,
    ...toRefs(awards),
    maa_event_shop,
    load_weekly_plan_state,
    refresh_weekly_plan_metadata,
    update_weekly_plan_active,
    sync_active_weekly_plan,
    delete_weekly_plan,
    update_weekly_plan_activity_fallback
  }
})
