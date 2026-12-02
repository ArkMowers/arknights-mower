<script setup>
import { useGuiStore } from '@/stores/gui'
import SettingsRow from '@/configuration/kit/SettingsRow.vue'

const gui = useGuiStore()
</script>

<template>
  <SettingsRow
    label="运行日志布局"
    description="截图预览、今日任务和任务列表等模块在运行日志页中的位置。"
    data-settings-keywords="运行日志 布局 双栏 单栏 截图预览 任务列表 今日任务"
  >
    <n-button @click="gui.openRunningLogLayoutDialog">编辑布局</n-button>
  </SettingsRow>
</template>
