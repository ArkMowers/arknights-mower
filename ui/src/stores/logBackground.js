import { publicAsset } from '@/utils/publicAsset'
import goldenglow from '@/assets/christmas/goldenglow.webp'
import { computed, onScopeDispose, ref } from 'vue'
import { defineStore } from 'pinia'
import axios from 'axios'

const endpoint = `${import.meta.env.VITE_HTTP_URL || ''}/gui/log-background`
export const MAX_BACKGROUND_BYTES = 8 * 1024 * 1024

export const useLogBackgroundStore = defineStore('log-background', () => {
  const customUrl = ref('')
  const loaded = ref(false)
  const busy = ref(false)
  const error = ref('')
  const christmas = ref(false)
  const showChristmas = computed(() => christmas.value && !customUrl.value)
  const url = computed(() =>
    showChristmas.value ? goldenglow : customUrl.value || publicAsset('/bg.webp')
  )
  // 已下载并解码完成的背景图地址。运行日志页在它与 url 相同后才显示背景，
  // 避免先闪过默认图再换成自定义图，或图片边下载边显示。
  const readyUrl = ref('')
  let loading = null
  let preparingUrl
  let disposed = false

  function setChristmas(active) {
    if (christmas.value === active) return
    christmas.value = active
    if (!customUrl.value && (loaded.value || error.value)) void prepare()
  }

  function replace(blob) {
    if (disposed) return
    const previous = customUrl.value
    customUrl.value = blob ? URL.createObjectURL(blob) : ''
    if (previous) URL.revokeObjectURL(previous)
  }

  async function prepare() {
    const target = url.value
    if (disposed || readyUrl.value === target || preparingUrl === target) return
    preparingUrl = target
    if (typeof Image === 'function') {
      const image = new Image()
      try {
        if (image.decode) {
          image.src = target
          await image.decode()
        } else {
          await new Promise((done) => {
            image.onload = image.onerror = done
            image.src = target
          })
        }
      } catch {
        // 解码失败时照常交给 CSS 背景显示，不让背景一直隐藏。
      }
    }
    if (preparingUrl === target) preparingUrl = undefined
    if (!disposed && url.value === target) readyUrl.value = target
  }

  function accept(response) {
    if (response.status === 204) replace(null)
    else if (response.data instanceof Blob && response.data.type === 'image/webp')
      replace(response.data)
    else throw new Error('背景图响应无效')
  }

  async function load() {
    if (loading) return loading
    if (loaded.value) {
      void prepare()
      return true
    }
    busy.value = true
    error.value = ''
    loading = (async () => {
      try {
        accept(await axios.get(endpoint, { responseType: 'blob', timeout: 10000 }))
        loaded.value = true
        return true
      } catch {
        error.value = '运行日志背景图读取失败，请重试。'
        return false
      } finally {
        busy.value = false
        loading = null
        void prepare()
      }
    })()
    return loading
  }

  async function upload(file) {
    if (busy.value || !loaded.value) return false
    if (!file || !['image/png', 'image/jpeg', 'image/webp'].includes(file.type)) {
      error.value = '请选择 PNG、JPEG 或 WebP 图片。'
      return false
    }
    if (file.size > MAX_BACKGROUND_BYTES) {
      error.value = '图片不能超过 8 MiB。'
      return false
    }
    busy.value = true
    error.value = ''
    try {
      accept(
        await axios.put(endpoint, file, {
          headers: { 'Content-Type': file.type },
          responseType: 'blob',
          timeout: 30000
        })
      )
      void prepare()
      return true
    } catch (failure) {
      const blob = failure?.response?.data
      let message = ''
      if (blob instanceof Blob) {
        try {
          message = JSON.parse(await blob.text()).message || ''
        } catch {
          // 错误响应可能不是 JSON。
        }
      }
      error.value = message || '运行日志背景图保存失败，请重试。'
      return false
    } finally {
      busy.value = false
    }
  }

  async function reset() {
    if (busy.value || !loaded.value || !customUrl.value) return false
    busy.value = true
    error.value = ''
    try {
      const response = await axios.delete(endpoint, { timeout: 10000 })
      if (response.status !== 204) throw new Error()
      replace(null)
      void prepare()
      return true
    } catch {
      error.value = '运行日志背景图恢复默认失败，请重试。'
      return false
    } finally {
      busy.value = false
    }
  }

  onScopeDispose(() => {
    disposed = true
    if (customUrl.value) URL.revokeObjectURL(customUrl.value)
  })

  return {
    customUrl,
    url,
    readyUrl,
    christmas,
    showChristmas,
    setChristmas,
    loaded,
    busy,
    error,
    load,
    upload,
    reset
  }
})
