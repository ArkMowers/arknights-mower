import { swap } from '@/utils/swap'
import { planReplacements } from './plan_bindings'

// 排班表里的干员名单 conf 字段（主表 conf 与副表 conf 同构；ling_xi 是枚举不是名单）
export const OPERATOR_CONF_FIELDS = [
  'rest_in_full',
  'exhaust_require',
  'workaholic',
  'resting_priority',
  'resting_priority_replacement',
  'free_room_exclusions',
  'resting_standby',
  'refresh_trading',
  'refresh_drained',
  'free_blacklist',
  'ope_resting_priority'
]

// ---- 以下三个复用于 PlanEditor.vue 的设施拖拽换位（swapSubstrings / swapTask / updateTrigger） ----

function swapSubstrings(str, source, target) {
  const placeholder = '__PLACEHOLDER__'
  let newStr = str.replace(new RegExp(source, 'g'), placeholder)
  newStr = newStr.replace(new RegExp(target, 'g'), source)
  newStr = newStr.replace(new RegExp(placeholder, 'g'), target)
  return newStr
}

function swapTask(tasks, source, target) {
  if (tasks) {
    const placeholder = '__PLACEHOLDER__'
    const has = (key) => Object.prototype.hasOwnProperty.call(tasks, key)
    if (has(source)) {
      tasks[placeholder] = tasks[source]
      delete tasks[source]
    }
    if (has(target)) {
      tasks[source] = tasks[target]
      delete tasks[target]
    }
    if (has(placeholder)) {
      tasks[target] = tasks[placeholder]
      delete tasks[placeholder]
    }
  }
}

function updateTrigger(trigger, source, target) {
  if (Array.isArray(trigger?.args)) {
    trigger.args = trigger.args.map((value) => {
      if (typeof value === 'string') return swapSubstrings(value, source, target)
      updateTrigger(value, source, target)
      return value
    })
  }
  for (const key in trigger) {
    if (key === 'left' || key === 'right') {
      if (typeof trigger[key] === 'string') {
        trigger[key] = swapSubstrings(trigger[key], source, target)
      } else if (typeof trigger[key] === 'object' && trigger[key] !== null) {
        updateTrigger(trigger[key], source, target)
      }
    }
  }
}

function swapPlanFacilities(
  mainPlan,
  backupPlans,
  activePlan,
  source,
  target,
  mainSettings,
  facilityLevels
) {
  swapTask(facilityLevels, source, target)
  if (activePlan === 'main') {
    swap(source, target, mainPlan)
  } else {
    swap(source, target, backupPlans[activePlan].plan)
  }

  if (activePlan !== 'main') swap(source, target, mainPlan)
  for (const [index, backup] of backupPlans.entries()) {
    if (String(index) !== String(activePlan)) swap(source, target, backup.plan)
    swapTask(backup.task, source, target)
    updateTrigger(backup.trigger, source, target)
  }
  for (const settings of [mainSettings, ...backupPlans.map((backup) => backup.conf)]) {
    if (settings?.drone_room === source) settings.drone_room = target
    else if (settings?.drone_room === target) settings.drone_room = source
  }
}

// 使用编辑器里的名单引用。救急排班只使用自己的黑名单，不关联普通排班的高级设置。
export function operatorReplacementState(plan, config) {
  const main_conf = Object.fromEntries(OPERATOR_CONF_FIELDS.map((field) => [field, plan[field]]))
  main_conf.free_blacklist = config ? config.free_blacklist : plan.rescue_free_blacklist
  main_conf.operator_mood_limits = plan.operator_mood_limits
  return {
    main_plan: plan.plan,
    main_conf,
    backup_plans: plan.backup_plans,
    backup_groups: plan.backup_groups,
    advanced_settings: config && {
      favorite: config.favorite,
      dorm_isolation: config.dorm_isolation
    }
  }
}

function advancedOperatorLists(settings) {
  return [settings?.favorite, ...(settings?.dorm_isolation ?? [])].filter(Array.isArray)
}

function replace_in_list(list, source, target) {
  if (!Array.isArray(list)) return
  for (let i = 0; i < list.length; i++) {
    if (list[i] === source) list[i] = target
  }
}

export function replace_plan_operators(plan, source, target) {
  if (!plan) return
  for (const key in plan) {
    const facility = plan[key]
    if (!facility || !Array.isArray(facility.plans)) continue
    for (const item of facility.plans) {
      if (item.agent === source) item.agent = target
      replace_in_list(item.replacement, source, target)
      for (const binding of item.group_bindings || []) {
        replace_in_list(binding.replacement, source, target)
      }
    }
  }
}

export function replace_conf_operators(conf, source, target) {
  if (!conf) return
  if (conf.operator_mood_limits && Object.hasOwn(conf.operator_mood_limits, source)) {
    conf.operator_mood_limits[target] = conf.operator_mood_limits[source]
    delete conf.operator_mood_limits[source]
  }
  for (const field of OPERATOR_CONF_FIELDS) {
    replace_in_list(conf[field], source, target)
    replace_in_list(conf.removed_operators?.[field], source, target)
  }
}

// 只处理 op_data.operators 下标。先跳过字符串常量，避免把组名或物资名里的文字当成条件。
const operatorReference =
  /'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*"|(\bop_data\s*\.\s*operators\s*\[\s*)(['"])([^'"\]]+)\2(\s*\])/g

function visitTriggerOperators(trigger, visit) {
  if (!trigger || typeof trigger !== 'object') return
  const node = Array.isArray(trigger.args) ? trigger.args : trigger
  for (const key of Array.isArray(node) ? node.keys() : ['left', 'right']) {
    const value = node[key]
    if (typeof value !== 'string') {
      visitTriggerOperators(value, visit)
      continue
    }
    const updated = value.replace(operatorReference, (match, prefix, quote, name, end) => {
      if (!name) return match
      const replacement = visit(name)
      return replacement ? prefix + quote + replacement + quote + end : match
    })
    if (updated !== value) node[key] = updated
  }
}

export function replace_trigger_operators(trigger, source, target) {
  visitTriggerOperators(trigger, (name) => (name === source ? target : undefined))
}

export function replace_task_operators(task, source, target) {
  if (!task) return
  for (const room in task) {
    replace_in_list(task[room], source, target)
  }
}

export function apply_operator_replace(state, source, target) {
  const { main_plan, main_conf, backup_plans, backup_groups, advanced_settings } = state
  replace_plan_operators(main_plan, source, target)
  replace_conf_operators(main_conf, source, target)
  for (const list of advancedOperatorLists(advanced_settings)) {
    if (!list.includes(source)) continue
    // 同组不能重名，跨组仍可重复。副表任务按岗位排列，不能这样合并。
    const names = new Set(list.map((name) => (name === source ? target : name)))
    list.splice(0, list.length, ...names)
  }
  for (const group of backup_groups || []) {
    replace_trigger_operators(group.trigger, source, target)
  }
  for (const backup of backup_plans || []) {
    replace_plan_operators(backup.plan, source, target)
    replace_conf_operators(backup.conf, source, target)
    replace_trigger_operators(backup.trigger, source, target)
    replace_task_operators(backup.task, source, target)
  }
}

// 被替换干员和目标已存在提示共用同一份名单。
export function collect_plan_operators(state) {
  const { main_plan, main_conf, backup_plans, backup_groups, advanced_settings } = state
  const seen = new Set()
  const add = (name) => {
    if (name) seen.add(name)
  }
  const collect_plan = (plan) => {
    if (!plan) return
    for (const key in plan) {
      const facility = plan[key]
      if (!facility || !Array.isArray(facility.plans)) continue
      for (const item of facility.plans) {
        add(item.agent)
        for (const r of planReplacements(item)) add(r)
      }
    }
  }
  const collect_conf = (conf) => {
    if (!conf) return
    for (const name of Object.keys(conf.operator_mood_limits ?? {})) add(name)
    for (const field of OPERATOR_CONF_FIELDS) {
      for (const name of conf[field] || []) add(name)
      for (const name of conf.removed_operators?.[field] || []) add(name)
    }
  }
  const collect_task = (task) => {
    if (!task) return
    for (const room in task) {
      for (const name of task[room] || []) add(name)
    }
  }
  collect_plan(main_plan)
  collect_conf(main_conf)
  for (const backup of backup_plans || []) {
    collect_plan(backup.plan)
    collect_conf(backup.conf)
    collect_task(backup.task)
    visitTriggerOperators(backup.trigger, add)
  }
  for (const group of backup_groups || []) visitTriggerOperators(group.trigger, add)
  for (const list of advancedOperatorLists(advanced_settings)) list.forEach(add)
  return [...seen]
}

export { swapPlanFacilities, swapSubstrings, swapTask, updateTrigger }
