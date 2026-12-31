import { ref } from 'vue'
import { normalizeManual } from './manual'
import { normalizeOverview } from './overview'
import { durationText } from './format'

function activityFor(item) {
  if (item.action === 'check') return { title: '检查公招位', detail: '读取当前招募状态' }
  if (item.action === 'refresh') {
    return item.refresh_at
      ? { title: '识别新标签', detail: '已刷新，正在读取标签' }
      : { title: '刷新标签', detail: '核对原标签并确认刷新' }
  }
  if (item.action === 'collect' || item.rush_at)
    return {
      title: '收取干员',
      detail: item.rush_at ? '已加急，确认招募结果' : '确认招募结果并检查新标签'
    }
  if (item.action === 'rush' && item.manual_id)
    return { title: '招募并加急', detail: '按所选标签招募后加急' }
  if (item.action === 'rush' || (item.hire_at && item.rush))
    return { title: '使用加急许可', detail: '加急完成后收取干员' }
  if (item.action === 'hire') {
    const duration = item.minutes ? '设置 ' + durationText(item.minutes) : '设置招募时长'
    return {
      title: '开始招募',
      detail: item.tags?.length ? '核对标签，' + duration : '不选标签，' + duration
    }
  }
}

export function commandFor(item) {
  if (!item) return null
  const command = { id: item.id, running: item.status === 'running' }
  if (command.running) {
    command.activity = activityFor(item)
    command.hired = !!item.hire_at
    command.rushed = !!item.rush_at
  }
  if (item.action === 'hire') command.hire = { tags: item.tags, minutes: item.minutes }
  else command[item.action] = true
  if (item.rush) command.rush = true
  return command
}

export function actionRequest(row, action, choice) {
  const data = { slot: row.slot, version: row.source.version ?? null, action }
  if (action === 'hire') {
    data.tags = [...choice.tags]
    data.minutes = choice.minutes
  }
  if (action === 'rush' && row.preview?.hire) data.parent_id = row.preview.id
  if (action === 'rush' && row.pending?.status === 'queued') data.manual_id = row.pending.id
  return data
}

export function createRecruitActions(axios, overview, manual, onCompleted) {
  const url = `${import.meta.env.VITE_HTTP_URL}/recruitment/actions`
  const state = ref({})
  const saving = ref(false)
  const error = ref('')
  let generation = 0
  let timer
  let disposed = false
  function reset() {
    clearTimeout(timer)
    generation++
    state.value = {}
    saving.value = false
    error.value = ''
  }
  function schedule() {
    if (typeof document === 'undefined') return
    clearTimeout(timer)
    const busy =
      state.value.actions?.length ||
      manual.data.value.items.some((item) => item.status === 'queued')
    timer = setTimeout(
      () => {
        if (document.hidden || manual.saving.value) schedule()
        else load()
      },
      busy ? 2500 : 25000
    )
  }
  async function load(operation) {
    if (disposed || saving.value) return
    const id = ++generation
    clearTimeout(timer)
    if (operation) saving.value = true
    try {
      const options = { timeout: 12000 }
      const request =
        operation?.action === 'undo'
          ? axios.delete(
              url +
                '/' +
                operation.row.preview.id +
                (operation.row.preview.hire && operation.row.preview.rush ? '?rush=1' : ''),
              options
            )
          : operation
            ? axios.post(
                url,
                actionRequest(operation.row, operation.action, operation.choice),
                options
              )
            : axios.get(url, options)
      const { data } = await request.catch(async (e) => {
        if (id !== generation || operation?.action !== 'collect' || e.response?.status !== 409)
          throw e
        // 用户点击时后台可能已经读到了另一轮招募。只取新快照，不重发收取。
        const latest = await axios.get(url, options)
        const current = latest.data?.slots?.find((s) => s.slot === operation.row.slot)
        if (
          current?.version === operation.row.source.version &&
          !latest.data.actions?.some((a) => a.slot === operation.row.slot)
        )
          throw e
        return latest
      })
      if (id !== generation || disposed) return
      if (
        !Array.isArray(data?.actions) ||
        !Array.isArray(data?.manual) ||
        !Array.isArray(data?.slots)
      )
        throw Error()
      const previous = state.value
      const finished = previous.actions?.filter((old) => !data.actions.some((a) => a.id === old.id))
      const completed =
        !operation &&
        (finished?.length ||
          manual.data.value.items.some(
            (old) => old.status === 'queued' && !data.manual.some((item) => item.id === old.id)
          ))
      error.value = ''
      state.value = data
      const slots = normalizeOverview({ slots: data.slots, recent_events: [] }).slots
      if (JSON.stringify(slots) !== JSON.stringify(overview.value.slots))
        overview.value = { ...overview.value, slots }
      if (!manual.saving.value && !manual.loading.value) {
        const next = normalizeManual({ items: data.manual })
        if (JSON.stringify(manual.data.value.items) !== JSON.stringify(next.items))
          manual.data.value = next
      }
      if (completed) onCompleted(finished?.some((a) => a.action === 'check'))
    } catch (e) {
      if (id !== generation) return
      const message =
        e.response?.data?.error ||
        (operation ? '未收到操作确认，请更新公招位后核对' : '公招位更新失败')
      if (!operation) {
        error.value = message
        return
      }
      const slot = operation.row.slot
      state.value = {
        ...state.value,
        errors: [
          ...(state.value.errors || []).filter((failure) => failure.slot !== slot),
          { slot, action: operation.action, error: message, updated_at: Date.now() / 1000 }
        ]
      }
    } finally {
      if (!disposed && generation === id) {
        saving.value = false
        schedule()
      }
    }
  }
  function dispose() {
    disposed = true
    reset()
  }
  return { state, saving, error, load, reset, dispose }
}
