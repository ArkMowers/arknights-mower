// 信用商店性价比阈值的参考值：按基建的发电站数和是否带线索号选择，数值来自罗德岛物价局。
// 只读写已有的 credit_shop_value_threshold，不保存所选的基建类型。
export const creditShopPresets = [
  { power: '2', clue: false, value: 0.045, label: '二电' },
  { power: '3', clue: false, value: 0.036, label: '三电' },
  { power: '2', clue: true, value: 0.043, label: '二电带线索号' },
  { power: '3', clue: true, value: 0.032, label: '三电带线索号' }
]

export const powerLabels = { 2: '二电', 3: '三电' }

// 已保存的阈值等于某个参考值时返回它；其他数值视为自定义。
export function matchCreditShopPreset(value) {
  const number = Number(value)
  if (value === null || value === '' || !Number.isFinite(number)) return null
  return creditShopPresets.find((preset) => Math.abs(preset.value - number) < 1e-9) ?? null
}

export function findCreditShopPreset(power, clue) {
  return (
    creditShopPresets.find((preset) => preset.power === power && preset.clue === Boolean(clue)) ??
    null
  )
}

// 排班中的发电站数，用于提示与基建一致的参考值；排班未设置发电站时为 0。
export function planPowerStations(plan) {
  if (!plan || typeof plan !== 'object') return 0
  return Object.entries(plan).filter(
    ([key, room]) => /^room_\d_\d$/.test(key) && room?.name === '发电站'
  ).length
}
