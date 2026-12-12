<script setup>
import { computed, inject } from 'vue'
import { configProfilesKey } from '@/composables/configProfiles'

const controller = inject(configProfilesKey, null)
const currentProfileName = computed(() => {
  const state = controller?.state.value
  return state?.profiles.find((profile) => profile.id === state.active_id)?.name || '尚未载入'
})
const importDisabled = computed(() => !controller || controller.writeDisabled.value)
const exportDisabled = computed(() => !controller || controller.readDisabled.value)

function openProfile(action) {
  if (action === 'import' ? importDisabled.value : exportDisabled.value) return
  return controller.open(action)
}
</script>

<template>
  <!-- 与设置分组使用同一套样式类：档案导入和导出共用标题栏“档案”菜单的流程。 -->
  <section
    id="profiles"
    class="settings-group config-profiles-settings"
    aria-labelledby="profiles-title"
  >
    <header class="settings-group-header">
      <div class="settings-group-heading">
        <h3 id="profiles-title" class="settings-group-title">档案</h3>
        <p class="settings-group-description">
          一份档案保存一整套设置、排班和本地数据。新建、切换和重命名档案在标题栏的“档案”菜单中。
        </p>
      </div>
    </header>
    <div class="settings-group-surface">
      <div class="settings-row">
        <div class="settings-row-text">
          <div class="settings-row-label">当前档案</div>
          <div class="settings-row-description">{{ currentProfileName }}</div>
        </div>
      </div>
      <div class="settings-row" data-settings-label="导入档案">
        <div class="settings-row-text">
          <div class="settings-row-label">从 ZIP 导入</div>
          <div class="settings-row-description">
            创建一份新档案并切换过去；导入时可以选择保留当前档案的哪些内容，其余来自 ZIP。
          </div>
        </div>
        <div class="settings-row-control">
          <n-button :disabled="importDisabled" @click="openProfile('import')">导入档案</n-button>
        </div>
      </div>
      <div class="settings-row" data-settings-label="导出当前档案">
        <div class="settings-row-text">
          <div class="settings-row-label">导出为 ZIP</div>
          <div class="settings-row-description">
            把当前档案的设置、排班和本地数据打包，便于迁移或分享给另一台电脑。
          </div>
        </div>
        <div class="settings-row-control">
          <n-button :disabled="exportDisabled" @click="openProfile('export')"
            >导出当前档案</n-button
          >
        </div>
      </div>
      <p v-if="!controller" class="settings-block config-profiles-missing" role="status">
        档案管理尚未载入，请重新加载页面后再试。
      </p>
    </div>
  </section>
</template>

<style scoped>
.config-profiles-missing {
  margin: 0;
  color: var(--mower-text-muted);
}
</style>
