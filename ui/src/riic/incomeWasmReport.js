import { nativeIncomeSegments } from './incomeSegments'

const decoder = new TextDecoder('utf-8', { fatal: true })

// The reference Worker creates these keys even when the value is undefined.
// JSON cannot carry them. Preserve explicit nulls and all supplied values.
function browserResult(result) {
  for (const issue of result?.diagnostics ?? []) {
    if (!Object.hasOwn(issue, 'severity')) issue.severity = undefined
  }
  const inputs = result?.simulationReport?.inputs
  const assumptions = result?.simulationReport?.production?.assumptions
  if (assumptions && !Object.hasOwn(assumptions, 'droneRoomId')) assumptions.droneRoomId = undefined
  if (inputs?.options && !Object.hasOwn(inputs.options, 'observeInterval'))
    inputs.options.observeInterval = undefined
  for (const room of inputs?.schedule?.rooms ?? []) {
    if (!Object.hasOwn(room, 'product')) room.product = undefined
    for (const slot of room.slots) {
      if (!Object.hasOwn(slot, 'groupBindings')) slot.groupBindings = undefined
      if (!Object.hasOwn(slot, 'metadata')) slot.metadata = undefined
    }
  }
  return result
}

export function reply(bytes) {
  const response = JSON.parse(decoder.decode(bytes))
  if (!response || Object.keys(response).length !== 1) throw new Error('演算响应格式无效')
  if (Object.hasOwn(response, 'error')) throw new Error(response.error)
  if (!Object.hasOwn(response, 'result')) throw new Error('演算响应格式无效')
  return response.result
}

function invalid() {
  throw new Error('演算分段数据格式不兼容')
}

// Slot names come from the room catalog, never from a plan. Check each
// placement before turning cell numbers into object keys.
function unpackPositions(table) {
  const { slots, operators, rows } = table ?? {}
  if (
    !Array.isArray(rows) ||
    !Array.isArray(operators) ||
    !Array.isArray(slots) ||
    !slots.length ||
    !slots.every((k) => typeof k === 'string' && /^[a-z0-9_]+_[0-9]+$/.test(k)) ||
    new Set(slots).size !== slots.length ||
    !operators.every((v) => typeof v === 'string')
  )
    invalid()
  const total = slots.length * operators.length
  if (!Number.isSafeInteger(total)) invalid()
  const seen = new Uint32Array(slots.length)
  for (let i = 0; i < rows.length; i++) {
    const pair = rows[i]
    if (!Array.isArray(pair) || pair.length !== 2) invalid()
    for (let j = 0; j < 2; j++) {
      const assigned = pair[j]
      if (!Array.isArray(assigned)) invalid()
      // Build each dictionary in one pass. Adding dozens of properties
      // individually slows down every later copy of this layout in V8.
      pair[j] = Object.fromEntries(
        assigned.map((cell) => {
          if (!Number.isSafeInteger(cell) || cell < 0 || cell >= total) invalid()
          const slot = cell % slots.length
          if (seen[slot] === i + 1) invalid()
          seen[slot] = i + 1
          return [slots[slot], operators[Math.floor(cell / slots.length)]]
        })
      )
    }
  }
  return rows
}

function unpackTimeline(timeline) {
  const templates = timeline?.intervalTemplates
  if (
    !Array.isArray(templates) ||
    !Array.isArray(timeline.operatorTracks) ||
    !Array.isArray(timeline.facilityTracks)
  )
    invalid()
  delete timeline.intervalTemplates
  for (const template of templates) {
    if (
      !Array.isArray(template) ||
      template.length !== 9 ||
      !template.slice(0, 6).every((v) => typeof v === 'string') ||
      !Number.isSafeInteger(template[6]) ||
      template[6] < 0 ||
      typeof template[7] !== 'string' ||
      typeof template[8] !== 'boolean'
    )
      invalid()
  }
  function expand(rows) {
    if (!Array.isArray(rows)) invalid()
    for (let i = 0; i < rows.length; i++) {
      const row = rows[i]
      if (!Array.isArray(row) || row.length !== 9) invalid()
      const [idx, id, start, end, duration, a, b, e, status] = row
      if (
        !Number.isInteger(idx) ||
        idx < 0 ||
        idx >= templates.length ||
        typeof id !== 'string' ||
        !Number.isFinite(start) ||
        !Number.isFinite(end) ||
        !Number.isFinite(duration) ||
        (a !== null && !Number.isFinite(a)) ||
        (b !== null && !Number.isFinite(b)) ||
        (e !== null && !Number.isFinite(e)) ||
        typeof status !== 'string'
      )
        invalid()
      const [
        operatorId,
        operatorName,
        avatarUrl,
        roomId,
        roomName,
        roomType,
        slotIndex,
        slotKey,
        isDormitory
      ] = templates[idx]
      const v = {
        id,
        start,
        end,
        duration,
        operatorId,
        operatorName,
        avatarUrl,
        roomId,
        roomName,
        roomType,
        slotIndex,
        slotKey,
        isDormitory,
        startMorale: a ?? undefined,
        endMorale: b ?? undefined,
        efficiencyPercent: e ?? undefined,
        status
      }
      rows[i] = v
    }
  }
  for (const f of timeline.facilityTracks) {
    if (!Array.isArray(f?.slots)) invalid()
    for (const s of f.slots) expand(s?.intervals)
  }
  for (const o of timeline.operatorTracks) expand(o?.intervals)
}

function unpackLedger(production) {
  const { events, ledger } = production ?? {}
  const range = ledger?.entries,
    labels = ledger?.appliedReasons
  if (
    !Array.isArray(events) ||
    !Array.isArray(range) ||
    range.length !== 2 ||
    !Array.isArray(labels) ||
    !labels.every((x) => typeof x === 'string')
  )
    invalid()
  const [first, count] = range
  if (
    !Number.isSafeInteger(first) ||
    first < 0 ||
    !Number.isSafeInteger(count) ||
    count < 0 ||
    count > events.length ||
    !Number.isSafeInteger(first + count)
  )
    invalid()
  const entries = new Array(count),
    reasons = new Array(count)
  let n = 0
  for (let i = 0; i < events.length; i++) {
    const row = events[i]
    if (!Array.isArray(row)) {
      if (!Number.isFinite(row?.time) || typeof row.type !== 'string') invalid()
      continue
    }
    const [time, label, delta] = row
    if (
      row.length !== 3 ||
      n >= count ||
      !Number.isFinite(time) ||
      !Number.isInteger(label) ||
      label < 0 ||
      label >= labels.length ||
      !delta ||
      typeof delta !== 'object' ||
      Array.isArray(delta) ||
      !Object.values(delta).every(Number.isFinite)
    )
      invalid()
    const type = labels[label],
      reason = first + n + ':' + type
    events[i] = { time, type, delta }
    // Consumers may change a ledger entry independently of its event.
    entries[n] = { reason, delta: { ...delta } }
    reasons[n++] = reason
  }
  if (n !== count) invalid()
  ledger.entries = entries
  ledger.appliedReasons = reasons
}

// Each descriptor is [byte offset, element count] in this instance. No view
// may escape into the report, since preparing the next input frees the columns.
export function readRecorded(bytes) {
  const response = reply(bytes)
  if (response?.success === false) return response
  const result = response?.report
  const packet = result?.simulationReport?.compactSegments
  if (
    result?.success !== true ||
    !Array.isArray(packet?.operators) ||
    !Array.isArray(packet.rooms) ||
    !Array.isArray(response.moods)
  )
    invalid()

  function view(Type, descriptor) {
    if (!Array.isArray(descriptor) || descriptor.length !== 2) invalid()
    const [start, length] = descriptor
    if (
      !Number.isSafeInteger(start) ||
      start < 0 ||
      !Number.isSafeInteger(length) ||
      length < 0 ||
      start % Type.BYTES_PER_ELEMENT ||
      start + length * Type.BYTES_PER_ELEMENT > bytes.buffer.byteLength
    )
      invalid()
    return new Type(bytes.buffer, start, length)
  }
  packet.positions = unpackPositions(packet.positions)
  unpackTimeline(result.timelineData)
  unpackLedger(result.simulationReport.production)
  result.simulationReport.segments = nativeIncomeSegments(packet, {
    times: view(Float64Array, response.times),
    indexes: view(Uint32Array, response.indexes),
    widths: view(Uint32Array, response.widths),
    moods: response.moods.map((block) => view(Float64Array, block)),
    efficiency: view(Float64Array, response.efficiency)
  })
  delete result.simulationReport.compactSegments
  return browserResult(result)
}
