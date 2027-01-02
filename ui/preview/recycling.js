import model from '../../arknights_mower/data/recycling_model.json'
import { items, _meta } from '../../arknights_mower/data/growth_values.json'
import { materialRarities, recyclingExtraRate } from '../src/riic/recycling'

// 离线示例取同一份材料价值快照。切换日期时，明细、品质图和收益都随选中的记录变化。
const collections = [
  { operators: ['可颂', '拜松'], materials: { 全新装置: 2, 固源岩: 3, 聚酸酯块: 1 } },
  { operators: ['可颂'], materials: { 固源岩组: 3, 装置: 2 } },
  { operators: [], materials: { 糖: 2, 聚酸酯: 1, 全新装置: 2 } },
  { operators: ['拜松'], materials: { 固源岩: 1, D32钢: 1, 固源岩组: 2 } }
]
const prices = new Map(Object.values(items).map(({ name, value }) => [name, value]))
const extraRate = recyclingExtraRate(model)
const probabilities = new Map()
let perMaterial = 0
for (const [pool, rate] of [
  [model.ordinary, 1],
  [model.extra, extraRate]
]) {
  const total = pool.reduce((sum, item) => sum + item.weight, 0)
  for (const { name, weight } of pool) {
    const rarity = materialRarities.get(name)
    const probability = (weight / total) * (rate / (1 + extraRate))
    probabilities.set(rarity, (probabilities.get(rarity) ?? 0) + probability)
    perMaterial += probability * prices.get(name)
  }
}

export function previewRecyclingHistory(today, { startDate, endDate }, empty) {
  const records = []
  for (const [index, row] of collections.entries()) {
    const at = new Date(`${today}T09:30:00`)
    at.setDate(at.getDate() - index)
    const date = at.toLocaleDateString('sv-SE')
    if (empty || (startDate && date < startDate) || (endDate && date > endDate)) continue
    records.push({
      ...row,
      id: `preview-${index}`,
      collected_at: at.getTime() / 1000,
      upload_status: 'submitted'
    })
  }
  const counts = new Map()
  for (const row of records) {
    for (const [name, count] of Object.entries(row.materials)) {
      counts.set(name, (counts.get(name) || 0) + count)
    }
  }
  let actual = 0
  let expected = 0
  const materials = Array.from(counts, ([name, count]) => {
    const rarity = materialRarities.get(name)
    actual += count * prices.get(name)
    expected += count * perMaterial
    return { name, count, rarity }
  })
  const qualities = Array.from(probabilities, ([rarity, probability]) => ({
    rarity,
    probability
  })).sort((a, b) => a.rarity - b.rarity)
  return {
    total: records.length,
    records,
    materials,
    qualities: qualities
      .map(({ rarity }) => ({
        rarity,
        count: materials.reduce((sum, item) => sum + (item.rarity === rarity ? item.count : 0), 0)
      }))
      .filter((row) => row.count),
    comparison: {
      actual_sanity: actual,
      expected_sanity: expected,
      difference: actual - expected,
      per_material: perMaterial,
      extra_rate: extraRate,
      unknown_materials: [],
      qualities,
      valuation: { source: '离线示例 · ' + _meta.source },
      source: { source: model.source, sheet: model.sheet, ranges: model.ranges }
    }
  }
}
