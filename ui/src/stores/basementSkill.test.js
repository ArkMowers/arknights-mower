import { afterEach, describe, expect, it, vi } from 'vitest'
import { watch } from 'vue'
import axios from 'axios'
import { useBasementSkill } from './basementSkill'

vi.mock('axios', () => ({ default: { get: vi.fn() } }))

const { snapshot, loadOwnedOperators } = useBasementSkill()

function owned() {
  return {
    has_data: true,
    operators: [
      {
        name: '能天使',
        owned: true,
        phase: 2,
        level: 20,
        active_skills: [{ skill_key: 0, skill_level: 1 }],
        skills: [
          { skill_key: 0, skill_level: 0, status: 'replaced' },
          { skill_key: 0, skill_level: 1, status: 'active' }
        ]
      }
    ],
    base_conditions: { trade: 2 },
    message: '使用已同步的森空岛练度'
  }
}

async function read(data) {
  axios.get.mockResolvedValueOnce({ data })
  await loadOwnedOperators()
  return snapshot.value
}

afterEach(() => {
  snapshot.value = null
  vi.resetAllMocks()
})

describe('基建技能练度快照', () => {
  it('每次展开都重新请求，内容相同时保留快照且不通知观察者', async () => {
    const previous = await read(owned())
    const changed = vi.fn()
    const stop = watch(snapshot, changed, { flush: 'sync' })
    try {
      expect(await read(owned())).toBe(previous)
      expect(changed).not.toHaveBeenCalled()
      expect(axios.get).toHaveBeenCalledTimes(2)
      expect(axios.get).toHaveBeenLastCalledWith(
        expect.stringContaining('/basement-skill/operators')
      )
    } finally {
      stop()
    }
  })

  it.each([
    ['等级', (data) => data.operators[0].level++],
    ['持有状态未知', (data) => (data.operators[0].owned = null)],
    ['技能状态', (data) => (data.operators[0].skills[1].status = 'locked')],
    ['技能顺序', (data) => data.operators[0].skills.reverse()],
    ['生效技能', (data) => (data.operators[0].active_skills = [])],
    ['设施条件', (data) => (data.base_conditions.trade = 3)],
    ['提示', (data) => (data.message = '请同步森空岛干员数据')],
    ['同样数量的字段名称变化', (data) => (data.base_conditions = { power: 2 })],
    ['响应新增字段', (data) => (data.extra = null)]
  ])('%s变化时采用新响应，随后可恢复原值', async (_, change) => {
    const previous = await read(owned())
    const update = owned()
    change(update)
    const current = await read(update)
    expect(current).not.toBe(previous)
    expect(current).toEqual(update)
    expect(await read(owned())).toEqual(previous)
  })

  it('与当前快照比较，不能因上一次响应相同而保留被改过的值', async () => {
    const previous = await read(owned())
    previous.operators[0].skills[1].status = 'locked'
    expect(await read(owned())).toEqual(owned())
  })

  it('没有练度时清空已有记录，重复空快照可以复用，恢复同步后再次更新', async () => {
    const empty = () => ({
      has_data: false,
      operators: [],
      base_conditions: {},
      message: '请同步森空岛干员数据'
    })
    await read(owned())
    const current = await read(empty())
    expect(current).toEqual(empty())
    expect(await read(empty())).toBe(current)
    expect(await read(owned())).toEqual(owned())
  })

  it('并发展开只接收一次响应，请求结束后重新读取最新练度', async () => {
    axios.get.mockResolvedValueOnce({ data: owned() })
    const pending = loadOwnedOperators()
    expect(loadOwnedOperators()).toBe(pending)
    await pending
    expect(snapshot.value).toEqual(owned())
    expect(axios.get).toHaveBeenCalledTimes(1)
    const updated = owned()
    updated.operators[0].level++
    expect(await read(updated)).toEqual(updated)
    expect(axios.get).toHaveBeenCalledTimes(2)
  })

  it('并发读取共用请求，失败不清空快照，下一次展开仍可重试', async () => {
    const previous = await read(owned())
    axios.get.mockRejectedValueOnce(new Error('读取失败'))
    const pending = loadOwnedOperators()
    expect(loadOwnedOperators()).toBe(pending)
    await expect(pending).rejects.toThrow('读取失败')
    expect(snapshot.value).toBe(previous)
    expect(await read(owned())).toBe(previous)
    expect(axios.get).toHaveBeenCalledTimes(3)
  })
})
