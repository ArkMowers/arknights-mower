import { ref } from 'vue'
import { describe, expect, it, vi } from 'vitest'
import { actionRequest, commandFor, createRecruitActions } from './actions'
import { officeCurrent } from './office'
import { emptyOverview } from './overview'

const base = { slot: 1, source: { version: 'snapshot' } }
const response = (actions = []) => ({
  data: { actions, slots: emptyOverview().slots, manual: [], stock: { hire: { count: 38 } } }
})
function create(axios) {
  const manual = { data: ref({ items: [] }), loading: ref(false), saving: ref(false) }
  return createRecruitActions(axios, ref(emptyOverview()), manual, vi.fn())
}

describe('按公招位提交操作', () => {
  it('提交计算器带回的特种干员短时招募', () => {
    expect(actionRequest(base, 'hire', { tags: ['特种干员'], minutes: 230 })).toEqual({
      slot: 1,
      version: 'snapshot',
      action: 'hire',
      tags: ['特种干员'],
      minutes: 230
    })
  })

  it('排队时不显示执行动效，按实际许可消耗切换招募、加急和收取提示', () => {
    const action = { action: 'hire', tags: ['输出'], minutes: 540, rush: true, status: 'queued' }
    expect(commandFor(action).activity).toBeUndefined()
    action.status = 'running'
    expect(commandFor(action).activity).toEqual({
      title: '开始招募',
      detail: '核对标签，设置 9 小时'
    })
    action.hire_at = 100
    expect(commandFor(action).activity.title).toBe('使用加急许可')
    action.rush_at = 110
    expect(commandFor(action).activity.title).toBe('收取干员')
    expect(
      commandFor({ action: 'refresh', status: 'running', refresh_at: 120 }).activity.title
    ).toBe('识别新标签')
    expect(commandFor({ action: 'check', status: 'running' }).activity.title).toBe('检查公招位')
  })

  it('按公招位和版本提交检查，完成后更新数据并标明失败的公招位', async () => {
    const check = { action: 'check', slot: 1, id: 11, status: 'queued' }
    const done = vi.fn()
    const axios = {
      post: vi.fn().mockResolvedValue(response([check])),
      get: vi
        .fn()
        .mockResolvedValueOnce(response([{ ...check, status: 'running' }]))
        .mockResolvedValueOnce({
          data: { ...response().data, errors: [{ slot: 1, id: 11, error: '未能识别计时' }] }
        })
    }
    const actions = createRecruitActions(
      axios,
      ref(emptyOverview()),
      { data: ref({ items: [] }), saving: ref(false), loading: ref(false) },
      done
    )
    expect(actionRequest({ slot: 3, source: {} }, 'check')).toEqual({
      action: 'check',
      slot: 3,
      version: null
    })
    await actions.load({ action: 'check', row: base })
    expect(axios.post.mock.calls[0][1]).toEqual({ action: 'check', slot: 1, version: 'snapshot' })
    await actions.load()
    expect(done).not.toHaveBeenCalled()
    await actions.load()
    expect(done).toHaveBeenCalledWith(true)
    expect(actions.error.value).toBe('')
    expect(actions.state.value.errors).toMatchObject([{ slot: 1, error: '未能识别计时' }])
    actions.dispose()
  })

  it('收取时版本已变化，只重新读取一次公招位，不向新一轮重发请求', async () => {
    const fresh = response()
    fresh.data.slots[0] = {
      slot: 1,
      state: 'recruiting',
      version: 'next',
      observed_finish_at: 7200
    }
    const axios = {
      post: vi
        .fn()
        .mockRejectedValue({ response: { status: 409, data: { error: '公招位已变化' } } }),
      get: vi.fn().mockResolvedValue(fresh)
    }
    const overview = ref(emptyOverview())
    const actions = createRecruitActions(
      axios,
      overview,
      { data: ref({ items: [] }), saving: ref(false), loading: ref(false) },
      vi.fn()
    )
    await actions.load({ action: 'collect', row: base })
    expect(axios.get).toHaveBeenCalledTimes(1)
    expect(axios.post).toHaveBeenCalledTimes(1)
    expect(overview.value.slots[0]).toMatchObject(fresh.data.slots[0])
    expect(actions.error.value).toBe('')
    expect(actions.state.value.errors).toBeUndefined()
    actions.dispose()
  })

  it('未收到提交确认时，提示只留在操作的公招位内', async () => {
    const actions = create({ post: vi.fn().mockRejectedValue(new Error()) })
    await actions.load({ action: 'collect', row: base })
    expect(actions.error.value).toBe('')
    expect(actions.state.value.errors).toMatchObject([
      { slot: 1, action: 'collect', error: '未收到操作确认，请更新公招位后核对' }
    ])
    actions.dispose()
  })

  it('追加加急指向原请求，稀有标签使用手动选择编号', () => {
    const item = { id: 7, action: 'hire', tags: ['输出'], minutes: 540, status: 'queued' }
    const row = { ...base, preview: commandFor(item) }
    expect(actionRequest(row, 'rush')).toEqual({
      slot: 1,
      action: 'rush',
      version: 'snapshot',
      parent_id: 7
    })
    expect(actionRequest({ ...base, pending: { id: 8, status: 'queued' } }, 'rush').manual_id).toBe(
      8
    )
    expect(commandFor({ ...item, status: 'running' }).running).toBe(true)
  })
  it('追加加急后第一次撤回只移除加急', async () => {
    const item = {
      id: 9,
      slot: 1,
      action: 'hire',
      tags: ['输出'],
      minutes: 540,
      rush: true,
      status: 'queued'
    }
    const axios = { delete: vi.fn().mockResolvedValue(response([{ ...item, rush: false }])) }
    const actions = create(axios)
    await actions.load({ row: { ...base, preview: commandFor(item) }, action: 'undo' })
    expect(axios.delete.mock.calls[0][0]).toMatch(/actions\/9\?rush=1$/)
    expect(actions.state.value.actions[0].rush).toBe(false)
    expect(actions.state.value.stock.hire.count).toBe(38)
    actions.dispose()
  })
  it('忽略账号切换前发出的读取，连续点击只提交一次', async () => {
    let resolve
    const axios = {
      get: vi.fn(
        () =>
          new Promise((done) => {
            resolve = done
          })
      ),
      post: vi.fn().mockResolvedValue(response([{ slot: 1, id: 2, action: 'collect' }]))
    }
    const actions = create(axios)
    const old = actions.load()
    actions.reset()
    const op = { row: base, action: 'collect' }
    await Promise.all([actions.load(op), actions.load(op)])
    resolve(response())
    await old
    expect(axios.post).toHaveBeenCalledTimes(1)
    expect(actions.state.value.actions[0].id).toBe(2)
    actions.dispose()
  })
})
it('跨越联络周期时估算次数并封顶，办公室无人时保留原读数', () => {
  const latest = {
    available: 0,
    observed_at: 10,
    remaining_seconds: 30,
    estimated_cycle_seconds: 100
  }
  expect(officeCurrent(latest, 141)).toMatchObject({ estimated: true, available: 2, nextAt: 240 })
  expect(officeCurrent(latest, 400)).toMatchObject({ full: true, available: 3, nextAt: null })
  expect(officeCurrent(latest, 400, { source: 'live', officeOccupied: false }).available).toBe(0)
})
