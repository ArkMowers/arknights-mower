<script setup>
import '@/styles/updates.css'
import ResourceActivityTimes from './ResourceActivityTimes.vue'

defineProps({
  info: { type: Object, required: true },
  job: Object,
  loading: Boolean,
  installing: Boolean,
  canInstall: Boolean,
  disabled: Boolean,
  compact: Boolean,
  installMessage: String,
  progressError: String
})
defineEmits(['check', 'install'])
</script>

<template>
  <div v-if="!compact" class="update-overview">
    <div class="update-installed">
      <span class="update-caption" data-settings-label="当前版本">当前版本</span>
      <strong class="update-version">{{
        info.current_display || info.current_version || '未安装'
      }}</strong>
      <span
        v-if="info.current_display && info.current_version"
        class="update-caption update-version-value"
        >{{ info.current_version }}</span
      >
    </div>
    <div class="update-actions">
      <slot name="actions" />
      <n-button :loading="loading" :disabled="installing || disabled" @click="$emit('check')"
        >检查更新</n-button
      >
      <n-button
        v-if="info.update_available === true"
        type="primary"
        :loading="installing"
        :disabled="!canInstall || disabled"
        @click="$emit('install')"
        >下载并安装</n-button
      >
    </div>
  </div>
  <div
    v-if="!compact && !info.error && (loading || info.update_available != null)"
    class="update-status"
    role="status"
    data-settings-label="最新版本"
  >
    <template v-if="loading">正在检查最新资源版本…</template>
    <template v-else>
      <n-tag v-if="info.update_available" size="small" :bordered="false" type="warning"
        >可更新</n-tag
      >
      <n-tag v-else size="small" :bordered="false" type="success">已是最新</n-tag>
      <span v-if="info.remote_display">最新版本 {{ info.remote_display }}</span>
      <span v-if="info.remote_version" class="update-caption update-version-value">{{
        info.remote_version
      }}</span>
    </template>
  </div>
  <ResourceActivityTimes v-if="!compact" :metadata="info.current_metadata" />
  <n-alert v-if="info.error" type="error" title="资源检查未完成" role="alert">{{
    info.error
  }}</n-alert>

  <div v-if="job" class="update-progress" aria-live="polite">
    <n-progress
      type="line"
      :percentage="job.progress ?? 100"
      :show-indicator="job.progress != null"
      :processing="installing"
      :status="job.status === 'error' ? 'error' : job.status === 'success' ? 'success' : 'default'"
    />
    <p>{{ job.message || installMessage }}</p>
    <p v-if="job.current" class="update-caption">
      已下载 {{ (job.current / 1048576).toFixed(1) }} MiB<span v-if="job.total">
        / {{ (job.total / 1048576).toFixed(1) }} MiB</span
      >
    </p>
    <p v-if="progressError">{{ progressError }}</p>
  </div>

  <slot v-if="!compact" name="preferences" />
  <p v-if="!compact" class="update-footnote">
    优先下载 OTA 增量包，不可用时自动下载整包。同一套 Mower
    的全部实例共用资源包，空闲时自动加载，无需重启 Mower。
  </p>
</template>
