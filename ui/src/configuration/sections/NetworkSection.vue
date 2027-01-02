<script setup>
import { computed } from 'vue'
import { useConfigStore } from '@/stores/config'
import { isRelayPage } from '@/utils/instanceToken'
import NetworkSettings from '@/components/NetworkSettings.vue'
import WebAccessSettings from '@/components/WebAccessSettings.vue'
import RelaySettings from '@/components/RelaySettings.vue'

// 网络与远程访问：下载用的代理，以及从其他设备访问 Mower 的方式。
// 多开管理器统一管理网络设置；访问端口与 Token 只在本实例可以修改时出现，远程访问页不再提供中转设置。
const config = useConfigStore()
const relay = isRelayPage()
const showNetwork = computed(
  () => !config.manager_owned_device || config.extra_settings_visible === true
)
</script>

<template>
  <div class="settings-stack">
    <NetworkSettings v-if="showNetwork" />
    <template v-if="config.web_access_editable">
      <WebAccessSettings />
      <RelaySettings v-if="!relay" />
    </template>
  </div>
</template>
