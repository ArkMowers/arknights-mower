// 任务配置和设置右侧导航的自定义顺序，保存在 gui.yml。分组可以整体调整顺序，条目只在自己的
// 分组内调整：任务的分组是调度器执行它的节奏，设置的分组是用途，都不随顺序改变。
// 保存的顺序中没有的分组或条目（例如新版本加入的任务）按默认顺序排在后面，已不存在的标识被忽略。

function sortByRank(items, ids = []) {
  const rank = new Map(ids.map((id, index) => [id, index]))
  return items
    .map((item, index) => ({ item, index, rank: rank.get(item.id) ?? ids.length + index }))
    .sort((a, b) => a.rank - b.rank || a.index - b.index)
    .map(({ item }) => item)
}

// groups: [{ id, title, ... }]；entries: [{ id, group, ... }]。返回带 items 的分组，没有条目的分组省略。
export function orderNavigation(groups, entries, order = {}) {
  return sortByRank(groups, order?.groups)
    .map((group) => ({
      ...group,
      items: sortByRank(
        entries.filter((entry) => entry.group === group.id),
        order?.entries
      )
    }))
    .filter((group) => group.items.length)
}

// 当前排列对应的保存内容。
export function navigationOrderOf(groups) {
  return {
    groups: groups.map((group) => group.id),
    entries: groups.flatMap((group) => group.items.map((item) => item.id))
  }
}

export function sameNavigationOrder(a, b) {
  return JSON.stringify(navigationOrderOf(a)) === JSON.stringify(navigationOrderOf(b))
}
