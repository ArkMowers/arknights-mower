import { reactive } from 'vue'

// 每个公招位单独保留提交结果。一次读取就能核对所有等待确认的组合。
export function createManualActions(manual, overview, loadStatistics) {
  const feedback = reactive({})
  let timer = null
  let checking = false
  let revision = 0

  function forSlot(slot) {
    const message = feedback[slot]
    if (!message) return null
    const current = manual.data.value.items.find((item) => item.slot === slot)
    return current && current.id !== message.id ? null : message
  }

  function scheduled() {
    return Object.values(feedback).filter((item) => item.scheduled)
  }

  function schedule(delay) {
    if (timer === null && !checking && scheduled().length) timer = setTimeout(checkPending, delay)
  }

  function review(requests = scheduled()) {
    let finished = false
    for (const request of requests) {
      const { id, slot, tagGroup } = request
      if (feedback[slot] !== request || !request.scheduled) continue
      const pending = manual.data.value.items.find((item) => item.id === id)
      if (manual.saving.value || manual.loading.value || manual.error.value) continue
      if (pending?.status_detail === 'no_permit') {
        delete feedback[slot]
        continue
      }
      if (pending || overview.loading.value || overview.error.value) continue
      const row = overview.data.value.slots.find((item) => item.slot === slot)
      const confirmed =
        tagGroup &&
        row?.state === 'recruiting' &&
        row.link_status === 'same_run' &&
        row.tag_group_id === tagGroup
      feedback[slot] = {
        id,
        slot,
        tone: confirmed ? 'success' : 'info',
        text: confirmed
          ? `${slot} 号位已开始招募`
          : `${slot} 号位的请求已结束，未能确认是否开始招募。`
      }
      finished = true
    }
    return finished
  }

  async function checkPending() {
    if (checking) return
    clearTimeout(timer)
    timer = null
    const requests = scheduled()
    if (!requests.length) return
    checking = true
    try {
      await Promise.all([manual.load(), overview.load()])
      if (review(requests)) await loadStatistics()
      for (const request of requests) {
        if (feedback[request.slot] !== request || ++request.attempts < 20) continue
        request.scheduled = false
        request.text = '尚未确认是否开始招募，请重新读取公招数据。'
      }
    } finally {
      checking = false
      schedule(3000)
    }
  }

  async function applyManual({ id, tags, minutes }) {
    const target = manual.data.value.items.find((item) => item.id === id)
    if (!target || manual.saving.value || forSlot(target.slot)?.scheduled) return
    const { slot } = target
    const version = revision
    const result = await manual.choose(id, tags, minutes)
    if (version !== revision) return
    if (!result) {
      feedback[slot] = { id, slot, tone: 'error', action: 'choose', text: manual.actionError.value }
      return
    }
    feedback[slot] = {
      id,
      slot,
      tone: 'info',
      scheduled: result.scheduled,
      attempts: 0,
      tagGroup: target.tag_group_id,
      text: result.scheduled
        ? `已提交 ${slot} 号位的招募请求，等待确认。`
        : '已保存所选标签。下次公招时，Mower 会先核对标签再尝试招募。'
    }
    await overview.load()
    schedule(1500)
  }

  async function cancelManual(id) {
    const target = manual.data.value.items.find((item) => item.id === id)
    if (!target || manual.saving.value) return
    const { slot } = target
    const version = revision
    const result = await manual.cancel(id)
    if (version !== revision) return
    if (!result) {
      feedback[slot] = {
        ...forSlot(slot),
        id,
        slot,
        tone: 'error',
        action: 'cancel',
        text: manual.actionError.value
      }
      return
    }
    feedback[slot] = {
      id,
      slot,
      tone: 'info',
      text:
        target.status === 'queued'
          ? `已取消 ${slot} 号位的招募请求`
          : `已跳过 ${slot} 号位的这组标签`
    }
    await overview.load()
  }

  function editPending(slot) {
    if (!feedback[slot]?.scheduled) delete feedback[slot]
  }
  function reset() {
    revision++
    clearTimeout(timer)
    timer = null
    for (const slot of Object.keys(feedback)) delete feedback[slot]
  }
  return { forSlot, applyManual, cancelManual, editPending, checkPending, review, reset }
}
