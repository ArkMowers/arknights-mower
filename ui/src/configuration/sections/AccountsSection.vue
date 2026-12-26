<script setup>
import SKLand from '@/components/SKLand.vue'
import ChatBotSetting from '@/components/ChatBotSetting.vue'
import DeferredSettingsPanel from '@/components/DeferredSettingsPanel.vue'

// 账号与服务：Mower 使用的外部账号与服务。
const loadYituliu = () => import('@/components/YituliuSyncSettings.vue')
</script>

<template>
  <div class="settings-stack">
    <SKLand anchor="skland-accounts" />
    <DeferredSettingsPanel anchor="yituliu" :load="loadYituliu" title="一图流同步设置" />
    <ChatBotSetting />
  </div>
</template>
