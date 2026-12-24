<script setup>
import { computed, onMounted, ref } from 'vue'
import { useLogBackgroundStore } from '@/stores/logBackground'
import SettingsRow from '@/configuration/kit/SettingsRow.vue'

const background = useLogBackgroundStore()
const pictureName = computed(() => {
  if (background.customUrl) return '自定义'
  return background.showChristmas ? '圣诞节' : '默认'
})
const picker = ref(null)

function select(event) {
  const file = event.target.files?.[0]
  event.target.value = ''
  if (file) void background.upload(file)
}

onMounted(() => void background.load())
</script>

<template>
  <SettingsRow
    class="log-background-preference"
    label="运行日志背景图"
    description="支持 PNG、JPEG 和 WebP，最大 8 MiB、2400 万像素。"
    data-settings-keywords="运行日志 背景图 自定义 图片 恢复默认"
  >
    <div
      class="log-background-preview"
      :class="{ 'log-background-preview--christmas': background.showChristmas }"
      :style="
        background.showChristmas && !background.loaded
          ? undefined
          : { backgroundImage: `url('${background.url}')` }
      "
      role="img"
      :aria-label="`${pictureName}运行日志背景图预览`"
    ></div>
    <input
      ref="picker"
      class="log-background-input"
      type="file"
      accept="image/png,image/jpeg,image/webp"
      aria-label="选择运行日志背景图"
      :disabled="background.busy || !background.loaded"
      @change="select"
    />
    <div class="log-background-actions">
      <n-button :disabled="background.busy || !background.loaded" @click="picker?.click()"
        >选择图片</n-button
      >
      <n-button
        :disabled="background.busy || !background.loaded || !background.customUrl"
        @click="background.reset"
        >恢复默认</n-button
      >
      <span role="status" class="log-background-status">{{
        background.busy ? '正在处理…' : `使用${pictureName}图片`
      }}</span>
    </div>
    <template v-if="background.error" #extra>
      <n-alert type="error" :show-icon="false" role="alert">
        {{ background.error }}
        <n-button
          v-if="!background.loaded"
          text
          :disabled="background.busy"
          @click="background.load"
          >重试</n-button
        >
      </n-alert>
    </template>
  </SettingsRow>
</template>

<style scoped>
.log-background-preview {
  flex: none;
  width: 112px;
  aspect-ratio: 16 / 9;
  border: 1px solid var(--mower-border);
  border-radius: calc(6px * var(--mower-corner-scale));
  corner-shape: var(--mower-corner-shape);
  background-size: cover;
  background-position: 65% 50%;
}
.log-background-preview--christmas {
  background-color: var(--christmas-paper);
  background-size: contain;
  background-repeat: no-repeat;
  background-position: center;
}
.log-background-actions {
  display: grid;
  grid-template-columns: auto auto;
  align-items: center;
  gap: 6px 8px;
}
.log-background-status {
  grid-column: 1 / -1;
  color: var(--mower-text-muted);
  font-size: 12px;
}
.log-background-input {
  display: none;
}
</style>
