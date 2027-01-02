import { normalizeBackupGroups } from '@/riic/vendor/scheduler/backupGroups'
import { planBindings, planReplacements } from '@/utils/plan_bindings'
import { OPERATOR_CONF_FIELDS, swapPlanFacilities } from '@/utils/plan_edit'
import { defineStore } from 'pinia'
import { ref, watch, computed, inject, nextTick, toRaw } from 'vue'
import axios from 'axios'
import { deepcopy } from '@/utils/deepcopy'
import { factory_product_ids } from '@/utils/base_products'

const createPlanStore = (id, endpoint, rescue = false) =>
  defineStore(id, () => {
    const initialized = ref(false)
    const save_conflict = ref('')
    const save_failed = ref(false)
    let revision
    const applyingPlan = ref(false)
    let readSequence = 0
    let editedWhilePaused = false
    let advancedSettingsSource = null
    function set_advanced_settings_source(source) {
      advancedSettingsSource = source
    }
    const ling_xi = ref(1)
    const mood_limits = ref(null)
    const operator_mood_limits = ref({})
    const exhaust_require = ref([])
    const rest_in_full = ref([])
    const ope_resting_priority = ref([])
    const default_dorm_order = ['dormitory_1', 'dormitory_2', 'dormitory_3', 'dormitory_4']
    const dorm_order = ref([...default_dorm_order])
    const resting_priority = ref([])
    const resting_priority_replacement = ref([])
    const free_room_exclusions = ref([])
    const resting_standby = ref([])
    const workaholic = ref([])
    const rescue_free_blacklist = ref([])
    const refresh_trading = ref([])
    const refresh_drained = ref([])

    const plan = ref({})
    const rescueExplicitLengths = new WeakMap()
    const facility_levels = ref({})

    const backup_plans = ref([])
    const backup_groups = ref([
      { id: 'default', name: '默认分组', trigger: {}, exclusive_with: [] }
    ])

    const operators = ref([])

    const left_side_facility = []

    const facility_operator_limit = {
      central: 5,
      meeting: 2,
      factory: 1,
      contact: 1,
      train: 2,
      recycle: 2
    }
    for (let i = 1; i <= 3; ++i) {
      for (let j = 1; j <= 3; ++j) {
        const facility_name = `room_${i}_${j}`
        const display_name = `B${i}0${j}`
        facility_operator_limit[facility_name] = 3
        left_side_facility.push({ label: display_name, value: facility_name })
      }
    }
    for (let i = 1; i <= 4; ++i) {
      facility_operator_limit[`dormitory_${i}`] = 5
    }
    for (let i = 1; i <= 3; ++i) {
      facility_operator_limit[`gaming_${i}`] = 1
    }

    function list2str(data) {
      return data.join(',')
    }

    function str2list(data) {
      return data && data != '' ? data.split(',') : []
    }

    function normalizeDormOrder(data) {
      const result = []
      for (const value of str2list(data)) {
        const match = value.match(/^(dormitory_[1-4])(?:_(low|\d+))?$/)
        const option = match && (match[2] === 'low' ? `${match[1]}_low` : match[1])
        if (option && !result.includes(option)) result.push(option)
      }
      return result.concat(default_dorm_order.filter((room) => !result.includes(room)))
    }

    function normalizeBackupDormOrder(conf) {
      const raw = conf.dorm_order
      const normalized = raw ? normalizeDormOrder(raw) : []
      const hasOverride =
        Object.prototype.hasOwnProperty.call(conf, 'dorm_order_override') &&
        conf.dorm_order_override != null
      const override = hasOverride
        ? Boolean(conf.dorm_order_override)
        : normalized.length > 0 && normalized.join(',') !== default_dorm_order.join(',')
      conf.dorm_order_override = override
      return override ? normalized : []
    }

    const backup_conf_convert_list = [...OPERATOR_CONF_FIELDS, 'dorm_order']

    function fill_empty(full_plan) {
      for (const i in facility_operator_limit) {
        const explicitLength = full_plan[i]?.plans.length ?? 0
        let count = 0
        if (!full_plan[i]) {
          count = facility_operator_limit[i]
          full_plan[i] = { name: '', plans: [] }
        } else {
          let limit = facility_operator_limit[i]
          if (full_plan[i].name == '发电站') {
            limit = 1
          } else if (full_plan[i].name == '贸易站') {
            if (!['lmd', 'orundum'].includes(full_plan[i].product)) {
              full_plan[i].product = 'lmd'
            }
          } else if (full_plan[i].name == '制造站') {
            if (!factory_product_ids.includes(full_plan[i].product)) {
              full_plan[i].product = 'gold'
            }
          }
          if (full_plan[i].plans.length < limit) {
            count = limit - full_plan[i].plans.length
          }
        }
        if (rescue && !rescueExplicitLengths.has(toRaw(full_plan[i])))
          rescueExplicitLengths.set(toRaw(full_plan[i]), explicitLength)
        for (let j = 0; j < count; ++j) {
          full_plan[i].plans.push({ agent: '', group: '', replacement: [] })
        }
      }
      return full_plan
    }

    function remove_empty_agent(input) {
      const result = {
        name: input.name,
        plans: []
      }
      if (['贸易站', '制造站'].includes(input.name)) {
        result.product = input.product
      }
      for (const i of input.plans) {
        if (i.agent) {
          result.plans.push(i)
        }
      }
      return result
    }

    function strip_plan(plan, backup = false) {
      const plan1 = {}

      for (const i in facility_operator_limit) {
        if (rescue && i.startsWith('dormitory')) {
          if (!backup || plan[i].plans.some((slot) => slot.agent)) {
            plan1[i] = {
              name: plan[i].name,
              plans: plan[i].plans.map((slot) => ({
                agent: slot.agent || (backup ? 'Current' : 'Free'),
                group: '',
                replacement: slot.replacement || []
              }))
            }
          }
          continue
        }
        if (
          rescue &&
          (i.startsWith('room_') || ['central', 'meeting', 'contact', 'recycle'].includes(i))
        ) {
          const facility = plan[i]
          let end = facility.plans.length
          while (end > 0 && !facility.plans[end - 1].agent) end--
          const raw = toRaw(facility)
          if (backup) end = Math.max(end, rescueExplicitLengths.get(raw) ?? 0)
          rescueExplicitLengths.set(raw, Math.max(end, rescueExplicitLengths.get(raw) ?? 0))
          if (end > 0) {
            plan1[i] = {
              name: facility.name,
              plans: deepcopy(facility.plans.slice(0, end)),
              ...(['制造站', '贸易站'].includes(facility.name) ? { product: facility.product } : {})
            }
          }
          continue
        }
        if (i.startsWith('room') && plan[i].name) {
          plan1[i] = remove_empty_agent(plan[i])
        } else {
          let empty = true
          for (const j of plan[i].plans) {
            if (j.agent) {
              empty = false
              break
            }
          }
          if (!empty) {
            plan1[i] = remove_empty_agent(plan[i])
          }
        }
      }

      return plan1
    }

    let importRead = null
    function load_plan({ afterImport = false } = {}) {
      // 导入后必须重新读取。此时重返救急编辑器应等待同一次读取，避免提前恢复自动保存。
      if (afterImport && !importRead) {
        importRead = readPlan().finally(() => {
          importRead = null
        })
      }
      return importRead ?? readPlan()
    }

    async function readPlan() {
      const sequence = ++readSequence
      // 救急编辑器重新挂载时，上一次保存可能还在等待响应。
      if (planSaveActive) {
        try {
          await wait_for_plan_save()
        } catch (error) {
          if (!save_conflict.value) throw error
        }
      }
      if (save_conflict.value || sequence !== readSequence) return
      const response = await axios.get(`${import.meta.env.VITE_HTTP_URL}/${endpoint}`, {
        params: { include_revision: 1 }
      })
      if (sequence !== readSequence) return
      applyingPlan.value = true
      try {
        applyPlan(response)
        revision = response.data.plan_revision
        editedWhilePaused = false
      } finally {
        applyingPlan.value = false
      }
    }

    function applyPlan(response) {
      ling_xi.value = response.data.conf.ling_xi
      mood_limits.value = response.data.conf.mood_limits ?? null
      operator_mood_limits.value = response.data.conf.operator_mood_limits ?? {}
      exhaust_require.value = str2list(response.data.conf.exhaust_require)
      rest_in_full.value = str2list(response.data.conf.rest_in_full)
      ope_resting_priority.value = str2list(response.data.conf.ope_resting_priority)
      dorm_order.value =
        rescue && !response.data.conf.dorm_order
          ? []
          : normalizeDormOrder(response.data.conf.dorm_order)
      resting_priority.value = str2list(response.data.conf.resting_priority)
      resting_priority_replacement.value = str2list(response.data.conf.resting_priority_replacement)
      free_room_exclusions.value = str2list(response.data.conf.free_room_exclusions)
      resting_standby.value = str2list(response.data.conf.resting_standby)
      workaholic.value = str2list(response.data.conf.workaholic)
      rescue_free_blacklist.value = str2list(response.data.conf.free_blacklist)
      refresh_trading.value = str2list(response.data.conf.refresh_trading)
      refresh_drained.value = str2list(response.data.conf.refresh_drained)
      const gamings = ['gaming_1', 'gaming_2', 'gaming_3']
      for (const key of gamings) {
        if (!response.data.plan1[key]) {
          response.data.plan1[key] = { plans: [] }
        }
      }
      for (const key of gamings) {
        for (const b of response.data.backup_plans) {
          if (!b.conf[key]) {
            b.conf[key] = { plans: [] }
          }
        }
      }
      facility_levels.value = deepcopy(response.data.facility_levels ?? {})
      plan.value = fill_empty(response.data.plan1)

      backup_groups.value = normalizeBackupGroups(deepcopy(response.data.backup_groups ?? []))
      backup_plans.value = response.data.backup_plans ?? []
      if (sub_plan.value !== 'main' && !backup_plans.value[sub_plan.value]) sub_plan.value = 'main'
      for (let b of backup_plans.value) {
        b.group_ids ??= ['default']
        b.type ??= 'global'
        b.group_tasks ??= []
        b.conf.mood_limits ??= null
        b.conf.operator_mood_limits ??= {}
        b.conf.removed_operators = Object.fromEntries(
          OPERATOR_CONF_FIELDS.map((field) => [field, str2list(b.conf.removed_operators?.[field])])
        )
        delete b.trigger_timing
        delete b.exit_trigger_timing
        for (const i of backup_conf_convert_list) {
          b.conf[i] = i === 'dorm_order' ? normalizeBackupDormOrder(b.conf) : str2list(b.conf[i])
        }
        b.plan = fill_empty(b.plan)
      }
      initialized.value = true
    }

    async function import_main_plan() {
      const { data } = await axios.get(`${import.meta.env.VITE_HTTP_URL}/plan`)
      facility_levels.value = deepcopy(data.facility_levels ?? {})
      plan.value = fill_empty(deepcopy(data.plan1))
      sub_plan.value = 'main'
    }

    function clear_rescue_bindings() {
      if (!rescue) return
      const runners = new Set(['但书', '龙舌兰', '佩佩', '可露希尔'])
      const fia_positions = new Set()
      for (const roster of [plan.value, ...backup_plans.value.map((backup) => backup.plan)]) {
        for (const [room, facility] of Object.entries(roster)) {
          for (const [index, slot] of facility.plans.entries()) {
            const replacements = planReplacements(slot)
            slot.group = ''
            delete slot.group_bindings
            const position = `${room}:${index}`
            if (slot.agent === '菲亚梅塔') fia_positions.add(position)
            if (
              slot.agent === '菲亚梅塔' ||
              (slot.agent === 'Current' && fia_positions.has(position))
            )
              continue
            slot.replacement = replacements.filter((name) => runners.has(name))
          }
        }
      }
    }

    async function load_operators() {
      const response = await axios.get(`${import.meta.env.VITE_HTTP_URL}/operator`)
      const option_list = []
      for (const i of response.data) {
        option_list.push({
          value: i,
          label: i
        })
      }
      operators.value = option_list
    }

    function serializeBackup(b) {
      b.conf.removed_operators = Object.fromEntries(
        OPERATOR_CONF_FIELDS.map((field) => [
          field,
          list2str(b.conf.removed_operators?.[field] ?? [])
        ]).filter(([, names]) => names)
      )
      delete b.trigger_timing
      delete b.exit_trigger_timing
      for (const i of backup_conf_convert_list) {
        b.conf[i] = list2str(b.conf[i])
      }
      return b
    }

    // 每份副表只保留一份保存快照。即使同一轮更新中先请求保存、后编辑，
    // 读取计算属性时也能拿到最新内容，不必等自动保存的监听回调执行。
    const backupSnapshots = new WeakMap()
    function backupSnapshot(backup) {
      let snapshot = backupSnapshots.get(backup)
      if (!snapshot) {
        // Vue 检查依赖时可能提前求值。让读取排班的调用方捕获错误，避免中断页面刷新。
        snapshot = computed(() => {
          let copy
          try {
            copy = deepcopy({ ...backup, plan: strip_plan(backup.plan, true) })
            return { value: serializeBackup(copy) }
          } catch (error) {
            return { error, stripped: copy !== undefined }
          }
        })
        backupSnapshots.set(backup, snapshot)
      }
      const result = snapshot.value
      if ('error' in result) {
        backupSnapshots.delete(backup)
        if (!result.stripped) throw result.error
      }
      return result
    }

    function assemblePlan() {
      const result = {
        default: 'plan1',
        facility_levels: deepcopy(facility_levels.value),
        plan1: strip_plan(plan.value),
        conf: {
          ling_xi: ling_xi.value,
          mood_limits: deepcopy(mood_limits.value),
          operator_mood_limits: deepcopy(operator_mood_limits.value),
          exhaust_require: list2str(exhaust_require.value),
          rest_in_full: list2str(rest_in_full.value),
          ope_resting_priority: list2str(ope_resting_priority.value),
          dorm_order: list2str(dorm_order.value),
          resting_priority: list2str(resting_priority.value),
          resting_priority_replacement: list2str(resting_priority_replacement.value),
          free_room_exclusions: list2str(free_room_exclusions.value),
          resting_standby: list2str(resting_standby.value),
          workaholic: list2str(workaholic.value),
          ...(rescue ? { free_blacklist: list2str(rescue_free_blacklist.value) } : {}),
          refresh_trading: list2str(refresh_trading.value),
          refresh_drained: list2str(refresh_drained.value)
        },
        backup_groups: deepcopy(backup_groups.value),
        backup_plans: backup_plans.value.map(backupSnapshot)
      }
      if (!rescue && advancedSettingsSource) result.advanced_settings = advancedSettingsSource()
      // 保持原有顺序，先记录所有救急副表的显式岗位长度，再报告名单转换错误。
      result.backup_plans = result.backup_plans.map((snapshot) => {
        if ('error' in snapshot) throw snapshot.error
        return snapshot.value
      })
      return result
    }

    function build_plan() {
      const result = assemblePlan()
      result.backup_plans = deepcopy(result.backup_plans)
      return result
    }

    const loaded = inject('loaded')
    const autosave_paused = ref(false)
    let planSaveRequest = Promise.resolve()
    let planSaveActive = false
    let pendingPlanSave = null
    let autosaveRequest = null
    let settingsRequest = null

    function recordConflict(error) {
      if (error.response?.data?.error === 'plan_changed') {
        const message = error.response.data.message
        save_conflict.value =
          typeof message === 'string' && message.trim()
            ? message
            : '排班已在别处更新，本页修改未保存'
        error.message = save_conflict.value
      }
    }

    async function with_plan_revision(saveSettings) {
      // 等本次编辑触发的排班保存结束。设置提交期间，后续排班保存也要等待，避免误判自身冲突。
      await nextTick()
      do {
        await wait_for_plan_save()
      } while (planSaveActive)
      settingsRequest = saveSettings(revision)
      try {
        return await settingsRequest
      } catch (error) {
        recordConflict(error)
        throw error
      } finally {
        settingsRequest = null
      }
    }

    async function send_pending_plan() {
      const request = pendingPlanSave
      pendingPlanSave = null
      try {
        if (settingsRequest) await settingsRequest.catch(() => {})
        if (save_conflict.value) throw new Error(save_conflict.value)
        const payload = deepcopy(assemblePlan())
        editedWhilePaused = false
        const response = await axios.post(`${import.meta.env.VITE_HTTP_URL}/${endpoint}`, payload, {
          params: { plan_revision: revision }
        })
        revision = response.data?.plan_revision ?? revision
        save_failed.value = false
        request.resolve(response)
      } catch (error) {
        recordConflict(error)
        save_failed.value = !save_conflict.value
        request.reject(error)
      } finally {
        if (pendingPlanSave) void send_pending_plan()
        else planSaveActive = false
      }
    }

    function save_plan() {
      ++readSequence
      if (!pendingPlanSave) {
        planSaveRequest = new Promise((resolve, reject) => {
          pendingPlanSave = { resolve, reject }
        })
      }
      if (!planSaveActive) {
        planSaveActive = true
        void Promise.resolve().then(send_pending_plan)
      }
      return planSaveRequest
    }

    async function wait_for_plan_save() {
      let request
      let response
      do {
        request = planSaveRequest
        response = await request
      } while (request !== planSaveRequest)
      if (save_conflict.value) throw new Error(save_conflict.value)
      return response
    }

    function autosave() {
      if (save_conflict.value) return
      if (autosave_paused.value) {
        editedWhilePaused = true
        return
      }
      const request = save_plan()
      if (request === autosaveRequest) return
      autosaveRequest = request
      request.catch((error) => {
        if (!save_conflict.value) console.error('排班保存失败', error)
      })
    }

    watch(autosave_paused, (paused) => {
      if (!paused && editedWhilePaused) autosave()
    })

    // 每份副表独立监听嵌套编辑，调整顺序时复用原有监听。
    const backupWatches = new Map()
    function watchBackups(backups) {
      const active = new Set(backups)
      for (const [backup, stop] of backupWatches) {
        if (!active.has(backup)) {
          stop()
          backupWatches.delete(backup)
        }
      }
      for (const backup of active) {
        if (!backupWatches.has(backup)) backupWatches.set(backup, watch(backup, autosave))
      }
    }

    // 读取时先撤下编辑监听，应用后立即按新排班重新监听。加载和恢复本身不保存。
    watch(
      () => !applyingPlan.value && (rescue ? initialized.value : loaded.value),
      (enabled, _, onCleanup) => {
        if (!enabled) return
        watchBackups(backup_plans.value)
        const stopBackups = watch(
          () => backup_plans.value.slice(),
          (backups) => {
            watchBackups(backups)
            autosave()
          }
        )
        const stopMain = watch(
          () => [
            plan.value,
            facility_levels.value,
            backup_groups.value,
            ling_xi.value,
            mood_limits.value,
            operator_mood_limits.value,
            exhaust_require.value,
            rest_in_full.value,
            ope_resting_priority.value,
            dorm_order.value,
            resting_priority.value,
            resting_priority_replacement.value,
            free_room_exclusions.value,
            resting_standby.value,
            workaholic.value,
            ...(rescue ? [rescue_free_blacklist.value] : []),
            refresh_trading.value,
            refresh_drained.value,
            ...(!rescue && advancedSettingsSource ? [advancedSettingsSource()] : [])
          ],
          autosave,
          { deep: true }
        )
        onCleanup(() => {
          stopMain()
          stopBackups()
          watchBackups([])
        })
      },
      { immediate: true, flush: 'sync' }
    )

    const groups = computed(() => {
      const result = []
      for (const facility in current_plan.value) {
        for (const p of current_plan.value[facility].plans) {
          for (const binding of planBindings(p)) {
            if (binding.group) result.push(binding.group)
          }
        }
      }
      return [...new Set(result)]
    })

    const all_groups = computed(() => {
      const names = new Set()
      for (const table of [plan.value, ...backup_plans.value.map((backup) => backup.plan)]) {
        for (const room of Object.values(table)) {
          for (const slot of room.plans) {
            for (const binding of planBindings(slot)) {
              if (binding.group) names.add(binding.group)
            }
          }
        }
      }
      return [...names]
    })

    const group_colors = computed(() =>
      Object.fromEntries([
        ['', 'transparent'],
        ...all_groups.value.map((name, index) => [
          name,
          `hsl(${(360 / all_groups.value.length) * index}, 80%, 45%)`
        ])
      ])
    )

    const sub_plan = ref('main')
    const current_plan = computed(() => {
      if (sub_plan.value == 'main') {
        return plan.value
      } else {
        return backup_plans.value[sub_plan.value].plan
      }
    })

    function swap_facilities(source, target, mainSettings) {
      swapPlanFacilities(
        plan.value,
        backup_plans.value,
        sub_plan.value,
        source,
        target,
        rescue ? null : mainSettings,
        facility_levels.value
      )
    }

    function import_main_facility(facility) {
      if (sub_plan.value === 'main' || !plan.value[facility]) return
      const source = plan.value[facility]
      const copied = deepcopy(source)
      if (rescue) {
        let end = source.plans.length
        while (end > 0 && !source.plans[end - 1].agent) end--
        rescueExplicitLengths.set(
          toRaw(copied),
          Math.max(end, rescueExplicitLengths.get(toRaw(source)) ?? 0)
        )
      }
      current_plan.value[facility] = copied
    }

    return {
      import_main_facility,
      swap_facilities,
      autosave_paused,
      save_conflict,
      save_failed,
      wait_for_plan_save,
      with_plan_revision,
      save_plan,
      set_advanced_settings_source,
      load_plan,
      import_main_plan,
      clear_rescue_bindings,
      load_operators,
      ling_xi,
      mood_limits,
      operator_mood_limits,
      exhaust_require,
      rest_in_full,
      resting_priority,
      resting_priority_replacement,
      free_room_exclusions,
      resting_standby,
      ope_resting_priority,
      workaholic,
      rescue_free_blacklist,
      refresh_trading,
      refresh_drained,
      dorm_order,
      plan,
      facility_levels,
      operators,
      facility_operator_limit,
      left_side_facility,
      build_plan,
      groups,
      all_groups,
      group_colors,
      backup_plans,
      backup_groups,
      sub_plan,
      current_plan,
      fill_empty
    }
  })

export const usePlanStore = createPlanStore('plan', 'plan')
export const useRescuePlanStore = createPlanStore('rescuePlan', 'rescue-plan', true)
