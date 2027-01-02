function staffMetric(key, label, people) {
  const single = people.length === 1 && (key === 'rest' || people[0].mood.known)
  return {
    key,
    label,
    people,
    mood: single,
    value: single ? (people[0].mood.known ? people[0].mood.value.toFixed(1) : '—') : people.length,
    unit: single ? '/ 24' : '人'
  }
}

// 分页只改变明细，概览和右侧导航始终按指标排列。
export function officeMetrics(state) {
  if (state.source === 'none') return []
  const {
    officeOperators,
    officeOccupied,
    synergyOperators,
    restingOperators,
    idleOperators,
    controlAura
  } = state
  const speed = synergyOperators.filter((op) => op.kind === 'speed' || op.kind === 'enabler')
  const crew = officeOperators.map((op) => ({ ...op, active: !op.mood.exhausted }))
  const efficiency = {
    key: 'speed',
    label: '联络效率',
    people: [...crew, ...speed],
    value: officeOccupied ? state.totalEfficiencyPercent : '—',
    unit: officeOccupied ? '%' : ''
  }
  const metrics = [efficiency]
  if (restingOperators.length) {
    const label = restingOperators.some((op) => op.mood.known && op.mood.value < 24)
      ? '心情恢复中'
      : restingOperators.every((op) => op.mood.known)
        ? '心情已满'
        : '心情未记录'
    metrics.push(staffMetric('rest', label, restingOperators))
  }
  if (idleOperators.length) metrics.push(staffMetric('idle', '空闲中', idleOperators))
  const helpers = synergyOperators.filter((op) => op.kind === 'mood')
  if (officeOccupied && (helpers.length || controlAura.count)) {
    const total = helpers
      .filter((op) => op.active)
      .reduce((n, op) => n + op.value, controlAura.reductionPerHour)
    const people = [
      ...helpers,
      ...controlAura.operators.filter((op) => !helpers.some((help) => help.name === op.name))
    ]
    metrics.push({
      key: 'save',
      label: '心情消耗减免',
      people,
      value: '−' + total.toFixed(2),
      unit: '/h',
      helper: helpers.find((op) => op.active)
    })
  }
  return metrics
}

export function officePages(metrics) {
  return metrics.flatMap((metric, index) => {
    const byPerson = metric.key === 'rest' || metric.key === 'idle'
    const count = byPerson ? Math.ceil(metric.people.length / 2) : 1
    return Array.from({ length: count }, (_, part) => ({
      key: metric.key + '-' + part,
      index,
      metric,
      people: byPerson ? metric.people.slice(part * 2, part * 2 + 2) : metric.people
    }))
  })
}

export function efficiencyFacts(state) {
  if (!state.officeOccupied) return []
  const bonus = state.officeOperators.reduce((sum, op) => sum + op.staffingBonus, 0)
  const skills = state.officeOperators.flatMap((op) => op.skills)
  const skill = skills.find((s) => s.bonusPercent > 0) || skills[0]
  const helper = state.synergyOperators.find((op) => op.active && op.kind === 'speed')
  // 联动效果已计入办公室技能，只有独立中枢加成需要另列。
  const facts = [
    { label: '基础效率', value: 100 },
    { label: '非涣散加成', value: bonus, icon: state.officeOperators[0]?.avatar },
    { label: '后勤加成', value: state.officeBonusWithoutControl - bonus, icon: skill?.iconUrl }
  ]
  if (state.controlSpeedBonus > 0)
    facts.push({ label: '中枢加成', value: state.controlSpeedBonus, icon: helper?.avatar })
  return facts
}
