import { polyphonic } from 'pinyin-pro'

// 只缓存这一批技能的文本和读音，不缓存查询结果、练度或筛选状态。
const catalogs = new WeakMap()
const UNREACHABLE = 0xffff

export function skillSearchText(skill) {
  return `${skill.skillname} ${skill.des.replace(/<[^>]*>/g, '')}`
}

function currentRows(items, catalog, include) {
  let count = 0
  for (const item of items) {
    for (const skill of item.childSkill) {
      if (include && !include(item, skill)) continue
      const row = catalog.rows.get(skill)
      if (!row || row.name !== skill.skillname || row.des !== skill.des) return false
      count++
    }
  }
  // 收窄筛选可复用已建好的读音表。若只有文本缓存，避免为已排除的行建立读音表。
  return count === catalog.count || Boolean(include && catalog.index)
}

function catalogFor(items, include, reuseOnly) {
  const cached = catalogs.get(items)
  if (reuseOnly && !cached?.index) return null
  if (cached && currentRows(items, cached, include)) return cached
  if (reuseOnly) return null

  const rows = new Map()
  let length = 0
  let count = 0
  for (const item of items) {
    for (const skill of item.childSkill) {
      if (include && !include(item, skill)) continue
      // 异常资源保留原筛选顺序，不能预先解析已被设施等条件排除的行。
      if (typeof skill?.des !== 'string' || typeof skill.skillname !== 'string') return null
      count++
      if (rows.has(skill)) continue
      const text = skillSearchText(skill)
      length += text.length
      if (text.length >= UNREACHABLE || rows.size >= UNREACHABLE || length > 1_000_000) return null
      rows.set(skill, { id: rows.size, name: skill.skillname, des: skill.des, text })
    }
  }
  const catalog = { rows, count }
  catalogs.set(items, catalog)
  return catalog
}

// 普通汉字和数值无法由拼音生成。允许跳字，逐个取最早位置给后续字符留出的空间最大。
function containsInOrder(text, query) {
  let pos = -1
  for (const char of query) {
    pos = text.indexOf(char, pos + 1)
    if (pos === -1) return false
  }
  return true
}

function indexReadings(rows) {
  const positions = new Map()
  for (const { id, text } of rows.values()) {
    const lower = text.toLowerCase()
    // 其他文字可能有声调、组合字符或代理对，交回原匹配器。
    if (!/^[\u4e00-\u9fff\x20-\x7e，。（）！“”？；：、·αβγ\s]+$/.test(lower)) return null
    for (let i = 0; i < lower.length; i++) {
      const char = lower[i]
      let list = positions.get(char)
      if (!list) {
        list = []
        positions.set(char, list)
      }
      // 高 16 位为技能行号，低 16 位为从 1 开始的字序。
      list.push((id << 16) | (i + 1))
    }
  }
  const chars = [...positions.keys()]
  const readings = polyphonic(chars.join(''), { type: 'array', toneType: 'none' })
  const initials = new Map()
  for (const [i, char] of chars.entries()) {
    const sounds = readings[i]
    if (!sounds?.length || sounds.some((s) => !s || s.length > 6)) return null
    const aliases = sounds.some((s) => s.includes('ü'))
      ? sounds.map((s) => s.replaceAll('ü', 'v'))
      : sounds
    const group = { sounds, aliases, positions: positions.get(char) }
    const letters = new Set(sounds.map((s) => s[0]))
    if (letters.has('ü')) letters.add('v')
    for (const initial of letters) {
      if (!initials.has(initial)) initials.set(initial, [])
      initials.get(initial).push(group)
    }
  }
  return initials
}

function matchReadings(index, size, query, useV = false) {
  // 每个查询前缀在各行只需保存最早结束位置，之后允许跳过任意字。
  const ends = [new Uint16Array(size)]
  for (let i = 0; i < query.length; i++) {
    if (!ends[i]) continue
    const rest = query.slice(i)
    for (const group of index.get(query[i]) || []) {
      const sounds = useV ? group.aliases : group.sounds
      // 与 pinyin-pro 的 every 一致。末音节可缩写，中间只取词典顺序的首个完整音节。
      const length = sounds.some((s) => s.startsWith(rest))
        ? rest.length
        : sounds.find((s) => rest.startsWith(s))?.length
      if (!length) continue
      const next = (ends[i + length] ??= new Uint16Array(size).fill(UNREACHABLE))
      for (const position of group.positions) {
        const row = position >>> 16
        const pos = position & 0xffff
        if (ends[i][row] < pos && pos < next[row]) next[row] = pos
      }
    }
  }
  return ends[query.length]
}

export function skillDescriptionMatcher(items, description, include) {
  const query = description.toLowerCase().replace(/\s/g, '')
  const literal = /^[\u4e00-\u9fff0-9+%.-]+$/.test(query)
  if (!literal && !/^[a-zü]{1,32}$/.test(query)) return null
  // 只输入一个字母时，原匹配器经常能在文本开头返回，不为首键建读音表。
  const catalog = catalogFor(items, include, !literal && query.length === 1)
  if (!catalog?.rows.size) return null
  const { rows } = catalog
  if (literal) return (skill) => containsInOrder(rows.get(skill).text, query)

  if (catalog.index === undefined) catalog.index = indexReadings(rows)
  if (!catalog.index) return null
  const normal = matchReadings(catalog.index, rows.size, query)
  // 两种模式各自匹配整个查询，不能在一条路径中混用普通读音和 v 替换。
  const withV =
    query.includes('v') && matchReadings(catalog.index, rows.size, query.replaceAll('ü', 'v'), true)
  return (skill) => {
    const { id } = rows.get(skill)
    return Boolean((normal && normal[id] !== UNREACHABLE) || (withV && withV[id] !== UNREACHABLE))
  }
}
