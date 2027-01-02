<script setup>
import SoftwareUpdate from '@/components/SoftwareUpdate.vue'
import ResourceUpdate from '@/components/ResourceUpdate.vue'

// 更新：Mower 与游戏资源依次排列，各有自己的检查、自动更新和本地安装方式。
// MAA 的下载和更新在“MAA”分类中。
</script>

<template>
  <div class="settings-stack">
    <SoftwareUpdate />
    <div id="resource-update"><ResourceUpdate /></div>
  </div>
</template>
