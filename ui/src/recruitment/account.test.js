import { describe, expect, it, vi } from 'vitest'
import { createRecruitmentAccount } from './account'

const status = (key = 'one') => ({
  binding: key ? { account_key: key, label: '同步账号' } : null,
  accounts: [{ account_key: 'one', label: '同步账号' }]
})

describe('公招统计账号', () => {
  it('读取不自动绑定，用户选择后才保存，取消不修改历史', async () => {
    const axios = {
      get: vi.fn().mockResolvedValue({ data: status(null) }),
      post: vi.fn().mockResolvedValue({ data: status() }),
      delete: vi.fn().mockResolvedValue({ data: status(null) })
    }
    const state = createRecruitmentAccount(axios)
    await state.load()
    expect(axios.post).not.toHaveBeenCalled()
    expect(state.data.value.binding).toBeNull()
    expect(await state.bind('one')).toBe(true)
    expect(axios.post).toHaveBeenCalledWith(
      expect.stringContaining('/recruitment/account'),
      { account_key: 'one' },
      { timeout: 15000 }
    )
    expect(state.data.value.binding.account_key).toBe('one')
    await state.clear()
    expect(state.data.value.binding).toBeNull()
  })

  it('错误提示说明失败的操作', async () => {
    const state = createRecruitmentAccount({
      get: vi.fn().mockRejectedValue(new Error('offline')),
      delete: vi.fn().mockRejectedValue(new Error('offline'))
    })
    await state.load()
    expect(state.error.value).toBe('读取统计账号失败，请重新读取公招数据。')
    await state.clear()
    expect(state.error.value).toBe('解除绑定失败，请重试。')
  })

  it('保存失败保留绑定，卸载后忽略未完成的返回', async () => {
    let finish
    const axios = {
      get: vi.fn().mockResolvedValue({ data: status() }),
      post: vi.fn().mockRejectedValue(new Error('network')),
      delete: vi.fn().mockImplementation(
        () =>
          new Promise((resolve) => {
            finish = resolve
          })
      )
    }
    const state = createRecruitmentAccount(axios)
    await state.load()
    expect(await state.bind('two')).toBe(false)
    expect(state.data.value.binding.account_key).toBe('one')
    expect(state.error.value).toBe('绑定账号失败，请重试。')
    const pending = state.clear()
    state.dispose()
    finish({ data: status(null) })
    await pending
    expect(state.data.value.binding.account_key).toBe('one')
    expect(await state.load()).toBe(false)
  })
})
