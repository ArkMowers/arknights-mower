<script setup>
import { computed, defineAsyncComponent, h, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { useGuiStore } from '@/stores/gui'
import ConfigurationSkeleton from '@/configuration/ConfigurationSkeleton.vue'

// 任务配置（/tasks）和设置（/settings）两条路由共用的页面。分开时按地址显示任务配置或设置，
// 两页都保留在缓存中；设置 → 界面中开启“任务配置与设置合为一页”后，两个地址都显示任务配置，
// 它在任务之后接着显示设置，在任务和设置之间滚动时地址变化，页面不会重新加载。
defineOptions({ name: 'ConfigurationPage' })

// 页面模块加载期间显示与页面同一版面的骨架，内容区不会空着。
const skeleton = (label) => ({ render: () => h(ConfigurationSkeleton, { label }) })
const TaskConfigPage = defineAsyncComponent({
  loader: () => import('./TaskConfig.vue'),
  loadingComponent: skeleton('正在加载任务配置'),
  delay: 0
})
const SettingsPage = defineAsyncComponent({
  loader: () => import('./Settings.vue'),
  loadingComponent: skeleton('正在加载设置'),
  delay: 0
})

const route = useRoute()
const gui = useGuiStore()
const combined = computed(() => gui.configurationLayout === 'combined')
// 离开这两个页面时保留最后一个，缓存中的页面不会在后台切换。
const page = ref(route.name === 'settings' ? 'settings' : 'tasks')
watch(
  () => route.name,
  (name) => {
    if (name === 'tasks' || name === 'settings') page.value = name
  }
)
</script>

<template>
  <KeepAlive>
    <TaskConfigPage v-if="combined || page === 'tasks'" key="tasks" />
    <SettingsPage v-else key="settings" />
  </KeepAlive>
</template>
