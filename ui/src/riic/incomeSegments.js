// The Worker owns the numeric blocks until it transfers them. Keep every sample,
// including both endpoints, and start a new block whenever the column order changes.
const format = 'income-segment-blocks-1'
const pending = new WeakMap()

function matches(row, keys, previous) {
  const actual = Object.keys(row)
  if (actual.length !== keys.length) return false
  for (let i = 0; i < keys.length; i++) {
    const key = keys[i]
    if (key !== actual[i] || (previous && row[key] !== previous[key])) return false
  }
  return true
}

export function createIncomeSegmentRecorder() {
  const blocks = []
  const positions = []
  const packet = { format, length: 0, blocks, positions }
  let block, position, slots, beds
  let offset = 0
  function trim() {
    if (block && offset !== block.values.length) block.values = block.values.slice(0, offset)
  }
  function record({ start, end, occupants, bedOccupants, morale, efficiencyPercent }) {
    if (
      !block ||
      offset === block.values.length ||
      !matches(morale, block.morale) ||
      !matches(efficiencyPercent, block.rooms)
    ) {
      trim()
      const ids = Object.keys(morale)
      const rooms = Object.keys(efficiencyPercent)
      block = {
        morale: ids,
        rooms,
        values: new Float64Array(1024 * (2 + ids.length + rooms.length))
      }
      blocks.push(block)
      offset = 0
    }
    if (
      !position ||
      !matches(occupants, slots, position.occupants) ||
      !matches(bedOccupants, beds, position.bedOccupants)
    ) {
      position = {
        index: packet.length,
        occupants: { ...occupants },
        bedOccupants: { ...bedOccupants }
      }
      slots = Object.keys(occupants)
      beds = Object.keys(bedOccupants)
      positions.push(position)
    }
    const values = block.values
    values[offset++] = start
    values[offset++] = end
    for (const key of block.morale) values[offset++] = morale[key]
    for (const key of block.rooms) values[offset++] = efficiencyPercent[key]
    packet.length++
  }
  return {
    record,
    finish() {
      trim()
      return packet
    }
  }
}

// Copy each row once, straight from the native columns into a transferable
// block. A later recruit cannot appear in observations before their arrival.
export function nativeIncomeSegments(packet, { times, indexes, widths, moods, efficiency }) {
  const { operators, rooms } = packet
  const length = indexes.length
  const positions = []
  const blocks = []
  const invalid = () => {
    throw new Error('演算分段数据格式不兼容')
  }
  if (
    times.length !== length * 2 ||
    widths.length !== length ||
    efficiency.length !== length * rooms.length
  )
    invalid()
  let block = 0
  let mood = 0
  let rate = 0
  let previous
  for (let i = 0; i < length;) {
    const width = widths[i]
    if (width > operators.length) invalid()
    let end = i + 1
    while (end < length && end - i < 1024 && widths[end] === width) end++
    const values = new Float64Array((end - i) * (2 + width + rooms.length))
    blocks.push({ morale: operators.slice(0, width), rooms, values })
    let offset = 0
    for (; i < end; i++) {
      const index = indexes[i]
      if (index !== previous) {
        if (index >= packet.positions.length) invalid()
        const [occupants, bedOccupants] = packet.positions[index]
        positions.push({ index: i, occupants, bedOccupants })
        previous = index
      }
      values[offset++] = times[i * 2]
      values[offset++] = times[i * 2 + 1]
      if (width) {
        while (block < moods.length && mood === moods[block].length) {
          block++
          mood = 0
        }
        const source = moods[block]
        if (!source || mood + width > source.length) invalid()
        for (let j = 0; j < width; j++) values[offset++] = source[mood++]
      }
      for (let j = 0; j < rooms.length; j++) values[offset++] = efficiency[rate++]
    }
  }
  if (mood !== (moods[block]?.length ?? 0) || moods.slice(block + 1).some((row) => row.length))
    invalid()
  return { format, length, blocks, positions }
}

function columns(keys) {
  return (
    Array.isArray(keys) &&
    new Set(keys).size === keys.length &&
    keys.every((key) => typeof key === 'string')
  )
}

function valid({ format: id, length, blocks, positions }) {
  if (id !== format || !Array.isArray(blocks) || !Array.isArray(positions)) return false
  let count = 0
  for (const block of blocks) {
    if (!columns(block?.morale) || !columns(block.rooms) || !(block.values instanceof Float64Array))
      return false
    const width = block.morale.length + block.rooms.length + 2
    if (!block.values.length || block.values.length % width) return false
    count += block.values.length / width
  }
  if (count !== length || (length && positions[0]?.index !== 0)) return false
  let last = -1
  for (const position of positions) {
    if (!Number.isInteger(position?.index) || position.index <= last || position.index >= count)
      return false
    for (const map of [position.occupants, position.bedOccupants]) {
      if (!map || typeof map !== 'object' || Array.isArray(map)) return false
    }
    last = position.index
  }
  return true
}

function* rows({ blocks, positions }, shared = false) {
  let index = 0
  let p = 0
  for (const { morale: ids, rooms, values } of blocks) {
    const mood = Object.fromEntries(ids.map((id) => [id, 0]))
    const efficiency = Object.fromEntries(rooms.map((id) => [id, 0]))
    let i = 0
    while (i < values.length) {
      if (positions[p + 1]?.index === index) p++
      const { occupants, bedOccupants } = positions[p]
      const start = values[i++]
      const end = values[i++]
      const morale = { ...mood }
      const efficiencyPercent = { ...efficiency }
      for (const key of ids) morale[key] = values[i++]
      for (const key of rooms) efficiencyPercent[key] = values[i++]
      yield {
        start,
        end,
        occupants: shared ? occupants : { ...occupants },
        bedOccupants: shared ? bedOccupants : { ...bedOccupants },
        morale,
        efficiencyPercent
      }
      index++
    }
  }
}

// Timeline intervals use the first efficiency and first/last morale. Keep both
// ends of every unchanged location/status run. Stability still reads every row.
export function* timelineSamples(packet, warmup, endpoints) {
  let last
  for (const row of rows(packet, true)) {
    if (
      !last ||
      row.occupants !== last.occupants ||
      last.start < warmup ||
      row.start < warmup ||
      row.end <= row.start ||
      last.end <= last.start ||
      Object.keys(last.morale).length !== Object.keys(row.morale).length ||
      Object.keys(row.morale).some(
        (id) => !Object.hasOwn(last.morale, id) || row.morale[id] <= 0 !== last.morale[id] <= 0
      )
    ) {
      if (last && last !== endpoints.at(-1)) endpoints.push(last)
      endpoints.push(row)
    }
    last = row
    yield row
  }
  if (last && last !== endpoints.at(-1)) endpoints.push(last)
}

export function pendingIncomePacket(report, key) {
  const saved = pending.get(report)
  if (
    saved &&
    key === 'segments' &&
    Object.getOwnPropertyDescriptor(report, key)?.get === saved.get
  )
    return saved.packet
}

export function incomeSegments(report) {
  const packet = pendingIncomePacket(report, 'segments')
  return packet
    ? { length: packet.length, [Symbol.iterator]: () => rows(packet) }
    : (report?.segments ?? [])
}

// Preserve the public, writable array API for direct consumers. Reading the
// summary or re-saving a report does not allocate hundreds of thousands of rows.
export function restoreIncomeSegments(result) {
  const report = result?.simulationReport
  if (!report || pendingIncomePacket(report, 'segments')) return
  let packet = report.segments
  if (packet == null || Array.isArray(packet)) return
  if (packet.format === 'income-segments-1') {
    const { values, morale, rooms, positions } = packet
    if (!columns(morale) || !columns(rooms)) throw new Error('演算分段数据格式不兼容')
    packet = {
      format,
      blocks: [{ values, morale, rooms }],
      positions,
      length: values?.length / (2 + morale.length + rooms.length)
    }
  }
  if (!valid(packet)) throw new Error('演算分段数据格式不兼容')
  function set(value) {
    pending.delete(report)
    Object.defineProperty(report, 'segments', {
      configurable: true,
      enumerable: true,
      writable: true,
      value
    })
    return value
  }
  const get = () => set(Array.from(rows(packet)))
  pending.set(report, { get, packet })
  Object.defineProperty(report, 'segments', { configurable: true, enumerable: true, get, set })
}
