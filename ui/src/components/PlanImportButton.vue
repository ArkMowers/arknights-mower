<script setup>
import { inject, onUnmounted, ref } from 'vue'
import { useMessage } from 'naive-ui'
import DocumentImport from '@vicons/carbon/es/DocumentImport'
import { useConfigStore } from '@/stores/config'

const props = defineProps({
  rescue: Boolean,
  disabled: Boolean,
  saves: { type: Object, required: true }
})
const axios = inject('axios')
const config = useConfigStore()
const plan = inject('planStore')
const message = useMessage()
const input = ref(null)
const busy = ref(false)
let disposed = false
onUnmounted(() => {
  disposed = true
})

function decodePlan({ name, content }) {
  const raw = atob(content)
  const bytes = new Uint8Array(raw.length)
  for (let i = 0; i < raw.length; i++) bytes[i] = raw.charCodeAt(i)
  return new File([bytes], name)
}

function fileChanged(event) {
  const file = event.target.files?.[0]
  event.target.value = ''
  if (file) return importPlan(file)
}

async function importPlan(file) {
  if (props.disabled || busy.value) return
  busy.value = true
  try {
    if (!file) {
      const api = window.pywebview?.api
      if (!api?.choose_plan_file) {
        input.value.click()
        return
      }
      const selected = await api.choose_plan_file()
      if (!selected || disposed || props.disabled) return
      if (selected.error) {
        message.error(selected.error)
        return
      }
      file = decodePlan(selected)
    }
    await uploadPlan(file)
  } catch {
    message.error('打开排班文件失败，请重试')
  } finally {
    busy.value = false
  }
}

async function uploadPlan(file) {
  try {
    await props.saves.pauseAndDrain()
  } catch (error) {
    message.error(error.message || '排班导入前保存失败')
    return
  }
  let keepPaused = false
  try {
    const form = new FormData()
    form.append('img', file)
    const url = `${import.meta.env.VITE_HTTP_URL}/import${props.rescue ? '?rescue=1' : ''}`
    const { data } = await axios.post(url, form)
    if (data !== '排班已加载') {
      message.error(data)
      return
    }
    keepPaused = true
    plan.sub_plan = 'main'
    if (!props.rescue) await config.load_config()
    await plan.load_plan({ afterImport: true })
    keepPaused = false
    message.success('成功导入排班表！')
  } catch (error) {
    message.error(
      keepPaused
        ? '排班已导入，但页面未能加载新内容。自动保存已暂停，请刷新页面后再编辑。'
        : error.response?.data?.message || '排班表上传失败'
    )
  } finally {
    if (!keepPaused) props.saves.resume()
  }
}
</script>

<template>
  <div
    data-no-update-drop
    @dragover.prevent
    @drop.prevent="$event.dataTransfer.files.length && importPlan($event.dataTransfer.files[0])"
  >
    <input ref="input" type="file" hidden @change="fileChanged" />
    <n-button data-tip="导入排班" :disabled="disabled || busy" @click="importPlan()">
      <template #icon>
        <n-icon><document-import /></n-icon>
      </template>
      导入排班
    </n-button>
  </div>
</template>
