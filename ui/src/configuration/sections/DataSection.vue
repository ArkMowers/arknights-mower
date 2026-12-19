<script setup>
import { computed } from 'vue'
import { storeToRefs } from 'pinia'
import { useConfigStore } from '@/stores/config'
import ConfigProfilesSettings from '@/components/ConfigProfilesSettings.vue'
import ConfigBackup from '@/components/ConfigBackup.vue'
import DepotHistorySettings from '@/components/DepotHistorySettings.vue'
import DeferredSettingsPanel from '@/components/DeferredSettingsPanel.vue'
import SettingsGroup from '../kit/SettingsGroup.vue'
import SettingsRow from '../kit/SettingsRow.vue'

// 数据与备份：档案与完整备份、磁盘占用，以及报表计算收益时使用的材料价值。
// 多开管理器未开放维护设置时，只保留档案导入导出和收益口径。
const config = useConfigStore()
const { runtime_platform, screenshot, screenshot_archive_limit_mb } = storeToRefs(config)
const desktop = computed(() => runtime_platform.value !== 'android')
const maintenance = computed(
  () => !config.manager_owned_device || config.extra_settings_visible === true
)
const inheritsFromManager = (key) =>
  config.manager_owned_device && config.manager_inherited_settings?.includes(key)

const archiveLimitGib = computed({
  get: () => screenshot_archive_limit_mb.value / 1024,
  set: (value) => {
    if (Number.isFinite(value))
      screenshot_archive_limit_mb.value = Math.max(0, Math.round(value * 1024))
  }
})
const loadIncome = () => import('@/components/IncomeSettings.vue')
</script>

<template>
  <div class="settings-stack">
    <ConfigProfilesSettings />
    <ConfigBackup v-if="maintenance" />

    <SettingsGroup
      v-if="maintenance"
      anchor="storage"
      title="截图与报错归档"
      description="运行时保存的截图和报错现场记录会占用磁盘空间。"
    >
      <SettingsRow v-if="desktop" label="截图保存时间">
        <template #description>
          普通截图保留多久，可以填小数；大于 0 且不足 5 分钟时按 5 分钟保留。设为 0
          时只为报错归档临时保留画面。
          <template v-if="inheritsFromManager('screenshot')">
            当前使用通用设置，请在多开管理器中修改或选择使用本实例值。
          </template>
        </template>
        <mower-input-number
          v-model:value="screenshot"
          :disabled="inheritsFromManager('screenshot')"
          :min="0"
          :input-props="{ 'aria-label': '截图保存时间' }"
        >
          <template #suffix>小时</template>
        </mower-input-number>
        <template v-if="screenshot === 0 || (screenshot > 0 && screenshot < 5 / 60)" #extra>
          <p v-if="screenshot === 0" class="settings-output" role="status">
            日常截图不写盘。发生需要归档的异常时，保存此前 5 分钟内缓存的画面和之后 5
            分钟的截图；内存中最多缓存 16 张、32 MiB。
          </p>
          <p v-else class="settings-output" role="status">
            截图会正常写盘，实际保存时间按 5 分钟计算。
          </p>
        </template>
      </SettingsRow>
      <SettingsRow label="报错归档空间上限">
        <template #description>
          所有报错归档最多占用的空间，超出后清理较早的归档；填 0 表示不限制。单条归档仍限 512
          MiB。普通截图按保存时间清理，不受这个上限影响。
          <template v-if="inheritsFromManager('screenshot_archive_limit_mb')">
            当前使用通用设置，请在多开管理器中修改或选择使用本实例值。
          </template>
        </template>
        <mower-input-number
          v-model:value="archiveLimitGib"
          :disabled="inheritsFromManager('screenshot_archive_limit_mb')"
          :min="0"
          :precision="2"
          :input-props="{ 'aria-label': '报错归档空间上限' }"
        >
          <template #suffix>GiB</template>
        </mower-input-number>
      </SettingsRow>
    </SettingsGroup>
    <DepotHistorySettings v-if="maintenance" />
    <DeferredSettingsPanel anchor="income" :load="loadIncome" title="材料价值与基报算法" />
  </div>
</template>
