import { ref } from 'vue'

function normalize(value) {
  if (
    !value ||
    !Array.isArray(value.accounts) ||
    (value.binding != null && !value.binding.account_key)
  ) {
    throw new Error('公招统计账号格式无效')
  }
  return { binding: value.binding || null, accounts: value.accounts.slice(0, 200) }
}

export function createRecruitmentAccount(axios) {
  const data = ref({ binding: null, accounts: [] })
  const loading = ref(false)
  const error = ref('')
  let sequence = 0
  let disposed = false

  async function request(method, key) {
    if (disposed) return false
    const current = ++sequence
    loading.value = true
    error.value = ''
    const url = `${import.meta.env.VITE_HTTP_URL}/recruitment/account`
    try {
      const response =
        method === 'post'
          ? await axios.post(url, { account_key: key }, { timeout: 15000 })
          : await axios[method](url, { timeout: 15000 })
      if (disposed || current !== sequence) return false
      data.value = normalize(response.data)
      return true
    } catch {
      if (!disposed && current === sequence) {
        error.value = {
          get: '读取统计账号失败，请重新读取公招数据。',
          post: '绑定账号失败，请重试。',
          delete: '解除绑定失败，请重试。'
        }[method]
      }
      return false
    } finally {
      if (!disposed && current === sequence) loading.value = false
    }
  }

  function dispose() {
    disposed = true
    sequence++
  }
  return {
    data,
    loading,
    error,
    load: () => request('get'),
    bind: (key) => request('post', key),
    clear: () => request('delete'),
    dispose
  }
}
