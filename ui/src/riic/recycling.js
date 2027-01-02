import { items } from '../../../arknights_mower/data/skill_data.json'

export const materialRarities = new Map(
  Object.values(items).map(({ name, rarity }) => [name, rarity])
)

// One extra draw follows each trip from zero points to the threshold.
export function recyclingExtraRate({ ordinary, point_threshold: threshold, points_by_rarity }) {
  if (!Number.isSafeInteger(threshold) || threshold <= 0) return null
  const weights = new Map()
  let total = 0
  for (const { name, weight } of ordinary) {
    const points = points_by_rarity[materialRarities.get(name)]
    if (!Number.isSafeInteger(points) || points < 0) return null
    total += weight
    weights.set(points, (weights.get(points) ?? 0) + weight)
  }
  const scoring = total - (weights.get(0) ?? 0)
  if (!scoring) return 0
  weights.delete(0)

  const expected = new Map()
  function drawsNeeded(remaining) {
    if (remaining <= 0) return 0
    if (expected.has(remaining)) return expected.get(remaining)
    // Waiting for a positive gain takes total / scoring draws on average.
    let sum = total
    for (const [points, weight] of weights) sum += weight * drawsNeeded(remaining - points)
    expected.set(remaining, sum / scoring)
    return sum / scoring
  }
  return 1 / drawsNeeded(threshold)
}
