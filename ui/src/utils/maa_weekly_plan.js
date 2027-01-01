import resourceStageOpenDays from '../../../arknights_mower/data/resource_stage_open_days.json'

export const WEEKDAYS = ['周一', '周二', '周三', '周四', '周五', '周六', '周日']

const GAME_TIMEZONE_OFFSET_HOURS = 8
const GAME_DAY_START_HOUR = 4
const GAME_DAY_OFFSET_MS = (GAME_TIMEZONE_OFFSET_HOURS - GAME_DAY_START_HOUR) * 60 * 60 * 1000

export function getGameDate(date) {
  return new Date(date.getTime() + GAME_DAY_OFFSET_MS).toISOString().slice(0, 10)
}

/**
 * Return the weekday index used by the game (Monday = 0, Sunday = 6).
 *
 * Arknights' daily reset is at 04:00 in UTC+8, so 00:00-03:59 still
 * belongs to the previous game day. Using UTC here also keeps the result
 * independent from the browser's local timezone.
 */
export function getGameWeekdayIndex(date = new Date()) {
  const day = new Date(date.getTime() + GAME_DAY_OFFSET_MS).getUTCDay()
  return day === 0 ? 6 : day - 1
}

export function getNextGameDayStart(date = new Date()) {
  const next = new Date(date)
  next.setUTCHours((GAME_DAY_START_HOUR - GAME_TIMEZONE_OFFSET_HOURS + 24) % 24, 0, 0, 0)
  if (next.getTime() <= date.getTime()) next.setUTCDate(next.getUTCDate() + 1)
  return next
}

export const STAGE_DISPLAY_NAMES = {
  '': '上次作战',
  Annihilation: '当期剿灭',
  'LS-6': '经验书',
  'CE-6': '龙门币',
  'AP-5': '红票',
  'SK-5': '碳本',
  'CA-5': '技能书',
  'PR-A-1': '医疗重装1',
  'PR-A-2': '医疗重装2',
  'PR-B-1': '狙击术师1',
  'PR-B-2': '狙击术师2',
  'PR-C-1': '先锋辅助1',
  'PR-C-2': '先锋辅助2',
  'PR-D-1': '近卫特种1',
  'PR-D-2': '近卫特种2',
  '1-7': '1-7'
}

// 与本地作战、库存规则共用原来的方案代号，提交新版 MAA 时才转换为前缀。
const supplyPresets = { CE: 'CE-6', LS: 'LS-6', CA: 'CA-5', AP: 'AP-5', SK: 'SK-5' }

export const PRESET_STAGES = Object.keys(STAGE_DISPLAY_NAMES)
export const ANNIHILATION_STAGE = 'Annihilation'
export const CHIP_STAGES = PRESET_STAGES.filter((stage) => /^PR-[ABCD]-[12]$/.test(stage))

export function promoteChipStageOrder(currentOrder = []) {
  const promoted = new Set([ANNIHILATION_STAGE, ...CHIP_STAGES])
  return [...promoted, ...currentOrder.filter((stage) => !promoted.has(stage))]
}

const STAGE_VALUE_MAP = Object.fromEntries(
  Object.entries(STAGE_DISPLAY_NAMES).map(([value, label]) => [label, value])
)

const ALWAYS_AVAILABLE_STAGES = new Set(['', 'Annihilation', '1-7', 'LS-6'])

export function formatStageLabel(value) {
  if (value in STAGE_DISPLAY_NAMES) {
    return STAGE_DISPLAY_NAMES[value]
  }
  if (typeof value === 'string' && value.endsWith('-HARD')) {
    return `${value.slice(0, -5)} 困难`
  }
  if (typeof value === 'string' && value.endsWith('-NORMAL')) {
    return `${value.slice(0, -7)} 标准`
  }
  return value
}

export function normalizeCreatedStage(label) {
  const normalizedLabel = typeof label === 'string' ? label.trim() : ''
  if (normalizedLabel in STAGE_VALUE_MAP) {
    return STAGE_VALUE_MAP[normalizedLabel]
  }
  if (normalizedLabel.endsWith('困难') || normalizedLabel.endsWith('磨难')) {
    return `${normalizedLabel.slice(0, -2)}-HARD`
  }
  if (normalizedLabel.endsWith('标准')) {
    return `${normalizedLabel.slice(0, -2)}-NORMAL`
  }
  return normalizedLabel
}

export function createStageOption(label, runner) {
  const stage = normalizeCreatedStage(label)
  const value =
    runner === 'maa' && Object.hasOwn(supplyPresets, stage) ? supplyPresets[stage] : stage
  return {
    label: formatStageLabel(value),
    value
  }
}

// 活动关卡把每种材料的库存写在名称后面，多种材料用逗号分隔。
export function splitStageInventoryLabel(label, stock = []) {
  const text = typeof label === 'string' ? label : ''
  const plain = () => ({ stageLabel: text, inventoryLabel: formatStageStock(stock) })
  if (!text.includes('库存')) return plain()
  const parts = text
    .split(/[,，]/)
    .map((part) => part.trim().match(/^(.+?)[（(]库存[:：](\d+)[）)]$/))
  if (parts.some((part) => !part)) return plain()

  const first = parts[0][1].trim()
  const separator = first.search(/[:：]/)
  if (parts.length > 1 && separator < 0) return plain()
  const stageLabel = parts.length > 1 ? first.slice(0, separator) : first
  // 刷新库存不会重读活动关卡。共享库存缺少某种材料时，才沿用标签中的数量。
  const drops = parts.map(([, label, previous], index) => {
    const name = (index === 0 ? first.slice(separator + 1) : label).trim()
    const count = stock.find((item) => item.name === name)?.count
    return { name, count: Number.isFinite(count) ? count : Number(previous) }
  })
  return { stageLabel, inventoryLabel: formatStageStock(drops) }
}

// 多种掉落分别标明材料，芯片的掉落顺序可能与关卡名中的职业顺序不同。
export function formatStageStock(materials) {
  if (!materials.some(({ count }) => Number.isFinite(count))) return ''
  const parts = materials.map(({ name, count }) => {
    const quantity = Number.isFinite(count) ? count.toLocaleString('zh-CN') : '—'
    if (materials.length === 1) return quantity
    const label = name.replace(/芯片组?$|作战记录$|^技巧概要·/, '')
    return `${label}\u00a0${quantity}`
  })
  return `库存：${parts.join('\u3000')}`
}

function normalizeOption(option) {
  if (!option || typeof option.value !== 'string') {
    return null
  }
  return {
    ...option,
    label:
      typeof option.label === 'string' && option.label
        ? option.label
        : formatStageLabel(option.value)
  }
}

export function dedupeStageOptions(options) {
  const seen = new Set()
  const result = []
  for (const rawOption of options) {
    const option = normalizeOption(rawOption)
    if (!option || seen.has(option.value)) {
      continue
    }
    seen.add(option.value)
    result.push(option)
  }
  return result
}

export function buildStageOptions(latestActivityOptions = [], runner) {
  return dedupeStageOptions([
    {
      label: STAGE_DISPLAY_NAMES[ANNIHILATION_STAGE],
      value: ANNIHILATION_STAGE
    },
    ...latestActivityOptions,
    ...PRESET_STAGES.filter((value) => value !== ANNIHILATION_STAGE).map((value) => {
      const [prefix] = value.split('-')
      const code = runner === 'maa' && supplyPresets[prefix] === value ? prefix : value
      const label = STAGE_DISPLAY_NAMES[value]
      return { label: code && code !== label ? `${label} (${code})` : label, value }
    })
  ])
}

export function collectConfiguredStageOptions(weeklyPlan = []) {
  const options = []
  for (const plan of weeklyPlan) {
    for (const stage of Array.isArray(plan?.stage) ? plan.stage : []) {
      if (typeof stage === 'string') {
        options.push(createStageOption(stage))
      }
    }
  }
  return dedupeStageOptions(options)
}

export function buildTableStageOptions(
  latestActivityOptions = [],
  weeklyPlan = [],
  manuallyAddedOptions = []
) {
  const latestByValue = new Map(
    latestActivityOptions
      .map(normalizeOption)
      .filter(Boolean)
      .map((option) => [option.value, option])
  )
  const options = dedupeStageOptions([
    { label: formatStageLabel(ANNIHILATION_STAGE), value: ANNIHILATION_STAGE },
    ...latestActivityOptions,
    ...collectConfiguredStageOptions(weeklyPlan),
    ...manuallyAddedOptions,
    ...PRESET_STAGES.filter((value) => value !== ANNIHILATION_STAGE).map((value) => ({
      label: formatStageLabel(value),
      value
    }))
  ])
  return options.map((option) =>
    latestByValue.has(option.value) ? { ...option, ...latestByValue.get(option.value) } : option
  )
}

export function mergeTableStageOrder(options, currentOrder = [], activityValues = []) {
  const optionsByValue = new Map(options.map((option) => [option.value, option]))
  const existingOptions = []
  for (const value of currentOrder) {
    const option = optionsByValue.get(value)
    if (option) {
      existingOptions.push(option)
      optionsByValue.delete(value)
    }
  }

  const activitySet = new Set(activityValues)
  const newActivityOptions = []
  for (const value of activityValues) {
    const option = optionsByValue.get(value)
    if (option) {
      newActivityOptions.push(option)
      optionsByValue.delete(value)
    }
  }
  const newAnnihilationOption = optionsByValue.get(ANNIHILATION_STAGE)
  if (newAnnihilationOption) {
    optionsByValue.delete(ANNIHILATION_STAGE)
  }

  const ordered = [...existingOptions]
  if (newAnnihilationOption) {
    ordered.unshift(newAnnihilationOption)
  }
  const annihilationIndex = ordered.findIndex((option) => option.value === ANNIHILATION_STAGE)
  let activityInsertIndex = annihilationIndex >= 0 ? annihilationIndex + 1 : 0
  while (CHIP_STAGES.includes(ordered[activityInsertIndex]?.value)) {
    activityInsertIndex += 1
  }
  ordered.splice(activityInsertIndex, 0, ...newActivityOptions)

  for (const option of optionsByValue.values()) {
    if (!activitySet.has(option.value)) {
      ordered.push(option)
    }
  }
  return ordered
}

export function isStageAvailableOnWeekday(stage, weekday) {
  if (!WEEKDAYS.includes(weekday) || ALWAYS_AVAILABLE_STAGES.has(stage)) {
    return true
  }
  for (const [prefix, days] of Object.entries(resourceStageOpenDays)) {
    if (stage.startsWith(prefix)) {
      return days.includes(weekday)
    }
  }
  return true
}

export function setStageForWeekday(weeklyPlan, weekday, stage, enabled, priorityOrder = []) {
  const plan = weeklyPlan.find((item) => item.weekday === weekday)
  if (!plan) {
    return []
  }

  const previousStages = Array.isArray(plan.stage) ? plan.stage : []
  const selected = new Set(previousStages)
  if (enabled) {
    selected.add(stage)
  } else {
    selected.delete(stage)
  }

  const ordered = []
  for (const value of priorityOrder) {
    if (selected.delete(value)) {
      ordered.push(value)
    }
  }
  for (const value of previousStages) {
    if (selected.delete(value)) {
      ordered.push(value)
    }
  }
  ordered.push(...selected)
  plan.stage = ordered
  return ordered
}

export function reorderWeeklyPlanStages(weeklyPlan, priorityOrder = []) {
  for (const plan of weeklyPlan) {
    const previousStages = Array.isArray(plan.stage) ? plan.stage : []
    const selected = new Set(previousStages)
    const ordered = []
    for (const value of priorityOrder) {
      if (selected.delete(value)) {
        ordered.push(value)
      }
    }
    for (const value of previousStages) {
      if (selected.delete(value)) {
        ordered.push(value)
      }
    }
    ordered.push(...selected)
    plan.stage = ordered
  }
}
