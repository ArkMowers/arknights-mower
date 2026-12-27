import model from '../../arknights_mower/data/recycling_model.json'

// 离线示例取同一份材料价值快照。切换日期时，明细、品质图和收益都随选中的记录变化。
const collections = [
  { operators: ['可颂', '拜松'], materials: { 全新装置: 2, 固源岩: 3, 聚酸酯块: 1 } },
  { operators: ['可颂'], materials: { 固源岩组: 3, 装置: 2 } },
  { operators: [], materials: { 糖: 2, 聚酸酯: 1, 全新装置: 2 } },
  { operators: ['拜松'], materials: { 固源岩: 1, D32钢: 1, 固源岩组: 2 } }
]
const perMaterial = 22.465256
const probabilities = [0.408697, 0.468358, 0.117906, 0.005039]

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
  const prices = [...model.ordinary, ...model.extra]
  let actual = 0
  let expected = 0
  const materials = Array.from(counts, ([name, count]) => {
    const { rarity, sanity } = prices.find((item) => item.name === name)
    actual += count * sanity
    expected += count * perMaterial
    return { name, count, rarity }
  })
  const qualities = probabilities.map((probability, index) => ({ rarity: index + 2, probability }))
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
      extra_rate: 0.052613,
      unknown_materials: [],
      qualities,
      valuation: { source: '离线示例 · 材料价值快照' },
      source: { source: model.source, sheet: model.sheet, ranges: model.ranges }
    }
  }
}
