<script setup>
import { h, ref } from 'vue'
import { NIcon, NImage } from 'naive-ui'
import DownloadOutline from '@vicons/ionicons5/es/DownloadOutline'

const props = defineProps({ src: { type: String, required: true } })

const image = ref(null)
defineExpose({ showPreview: () => image.value?.showPreview() })

function renderToolbar({ nodes }) {
  return [
    nodes.rotateCounterclockwise,
    nodes.rotateClockwise,
    nodes.resizeToOriginalSize,
    nodes.zoomOut,
    nodes.zoomIn,
    h(
      'a',
      {
        class: 'screenshot-preview-download',
        href: props.src,
        download: '',
        'data-tip': '下载原图',
        'aria-label': '下载原图'
      },
      [h(NIcon, { component: DownloadOutline, size: 28, 'aria-hidden': true })]
    ),
    nodes.close
  ]
}
</script>

<template>
  <n-image ref="image" :src="src" :render-toolbar="renderToolbar" />
</template>

<style scoped>
:global(.screenshot-preview-download) {
  display: inline-flex;
  padding: 0 8px;
  color: inherit;
}
</style>
