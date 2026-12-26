<script setup>
import { ref } from 'vue'
import { storeToRefs } from 'pinia'
import { useConfigStore } from '@/stores/config'
import { folder_dialog } from '@/utils/dialog'

// MAA 目录：与设置 → MAA → MAA 位置与连接中的是同一项。缺少目录的任务在提示里直接填写，
// 输入的内容按“确定”或回车后才写入，写入后提示消失，不会在输入第一个字时就收起。
const { maa_path } = storeToRefs(useConfigStore())
const draft = ref('')

function apply() {
  const value = draft.value.trim()
  if (value) maa_path.value = value
}

async function browse() {
  const folder = await folder_dialog()
  if (folder) maa_path.value = folder
}
</script>

<template>
  <form class="maa-path-field" @submit.prevent="apply">
    <n-input-group>
      <n-input
        v-model:value="draft"
        size="small"
        placeholder="@app/MAA"
        :input-props="{ 'aria-label': 'MAA 目录', spellcheck: false }"
      />
      <n-button size="small" @click="browse">浏览</n-button>
      <n-button size="small" type="primary" attr-type="submit" :disabled="!draft.trim()">
        确定
      </n-button>
    </n-input-group>
  </form>
</template>

<style scoped>
.maa-path-field {
  max-width: 420px;
  margin: 6px 0 0;
}
</style>
