<script setup>
import FolderIcon from '@vicons/ionicons5/es/FolderOpenOutline'
import SearchIcon from '@vicons/ionicons5/es/SearchOutline'
import SettingsGroup from '../src/configuration/kit/SettingsGroup.vue'
import SettingsRow from '../src/configuration/kit/SettingsRow.vue'
import { computed, ref } from 'vue'
import HelpText from '../src/components/HelpText.vue'
import WaitingSceneEditor from './WaitingSceneEditor.vue'
import { connectionFields, idleAction, idleActionPatch, idleOptions } from './connectionSettings.js'
import { editDeviceDraft, presetLabels } from '../src/utils/deviceSettings'

const props = defineProps({
  values: { type: Object, required: true },
  fields: { type: Array, required: true },
  disabled: Boolean
})
const emit = defineEmits(['update:values', 'browse'])
const categories = {
  设备连接: ['模拟器模板', '程序位置', '连接方式'],
  启动与恢复: ['游戏启动与空闲', '连接恢复'],
  性能与等待: ['性能', '运行参数'],
  可选设置: ['实例启动', '程序位置', '截图保存']
}
const selected = ref('设备连接')
const search = ref('')
const query = computed(() => search.value.trim().toLowerCase())

function categoryOf(field) {
  if (!field.shared_connection) return '可选设置'
  return (
    Object.keys(categories).find((name) => categories[name].includes(field.group)) ?? '设备连接'
  )
}

const applicable = computed(() => connectionFields(props.fields, props.values))
const available = computed(() =>
  Object.keys(categories).filter((name) =>
    applicable.value.some((field) => categoryOf(field) === name)
  )
)
const active = computed(() =>
  available.value.includes(selected.value) ? selected.value : available.value[0]
)

function selectCategory(name) {
  selected.value = name
  search.value = ''
}

const visibleFields = computed(() =>
  applicable.value.filter((field) => {
    if (!query.value) return true
    const keywords = [categoryOf(field), field.group, field.label, field.searchKeywords]
    if (field.group !== '截图保存') keywords.push('连接与启动')
    if (field.options) keywords.push(...options(field).map(({ label }) => label))
    if (field.kind === 'waiting_scene')
      keywords.push(...(field.scenes ?? []).flat(), '截图间隔', '等待次数')
    return keywords.join(' ').toLowerCase().includes(query.value)
  })
)
const sections = computed(() => {
  const names = query.value ? available.value : [active.value]
  return names.filter(Boolean).flatMap((category) => {
    const fields = visibleFields.value.filter((field) => categoryOf(field) === category)
    const groups = new Set([...categories[category], ...fields.map((field) => field.group)])
    return [...groups]
      .map((name) => ({ category, name, fields: fields.filter((field) => field.group === name) }))
      .filter((section) => section.fields.length)
  })
})
const backendKeys = ['device.screenshot_backend', 'device.touch_backend']
const enabled = (key) =>
  props.fields.some((field) => field.key === key && field.shared_connection) ||
  Object.hasOwn(props.values, key)

function options(field) {
  return field.options.map(([value, label]) => ({
    value,
    label:
      field.key === 'device.preset_id'
        ? `${presetLabels[value] || label} (${value.split('.')[0]})`
        : label
  }))
}

function toggle(field, checked) {
  if (props.disabled || field.read_only || field.shared_connection) return
  const next = { ...props.values }
  for (const key of backendKeys.includes(field.key) ? backendKeys : [field.key]) {
    if (checked)
      next[key] = JSON.parse(JSON.stringify(props.fields.find((item) => item.key === key).default))
    else delete next[key]
  }
  emit('update:values', next)
}

function change(field, value) {
  if (props.disabled || field.read_only || !enabled(field.key)) return
  const next = {
    ...props.values,
    ...(field.kind === 'idle_action' ? idleActionPatch(value) : { [field.key]: value })
  }
  if (backendKeys.includes(field.key)) {
    const device = Object.fromEntries(
      backendKeys.map((key) => [key.split('.')[1], props.values[key]])
    )
    const updated = editDeviceDraft(device, field.key.split('.')[1], value)
    for (const key of backendKeys) next[key] = updated[key.split('.')[1]]
  }
  emit('update:values', next)
}
</script>

<template>
  <div class="common-settings settings-shell">
    <div class="settings-toolbar">
      <div class="categories" role="group" aria-label="通用设置分类">
        <n-button
          v-for="name in available"
          :key="name"
          :secondary="!query && active === name"
          :quaternary="!!query || active !== name"
          :type="!query && active === name ? 'primary' : 'default'"
          :aria-pressed="!query && active === name"
          @click="selectCategory(name)"
        >
          {{ name }}
        </n-button>
      </div>
      <n-input
        v-model:value="search"
        clearable
        placeholder="搜索通用设置"
        aria-label="搜索通用设置"
      >
        <template #prefix
          ><n-icon><SearchIcon /></n-icon
        ></template>
      </n-input>
    </div>
    <n-empty v-if="!sections.length" description="没有匹配的配置项" />
    <SettingsGroup
      v-for="(section, index) in sections"
      :key="`${section.category}:${section.name}`"
      :title="query ? `${section.category} · ${section.name}` : section.name"
      :description="
        section.category === '可选设置' && section.category !== sections[index - 1]?.category
          ? '勾选后统一设置。已选择「使用本实例值」的实例仍使用各自的设置。'
          : ''
      "
    >
      <SettingsRow
        v-for="field in section.fields"
        :key="field.key"
        :stacked="field.kind === 'waiting_scene' || field.key.endsWith('.command')"
      >
        <template #label>
          <span v-if="field.shared_connection">{{ field.label }}</span>
          <n-checkbox
            v-else
            :checked="enabled(field.key)"
            :disabled="disabled || field.read_only"
            :aria-label="`统一设置${field.label}`"
            @update:checked="(checked) => toggle(field, checked)"
            >{{ field.label }}</n-checkbox
          >
          <help-text v-if="field.help" :label="`${field.label}说明`">{{ field.help }}</help-text>
        </template>
        <n-select
          v-if="field.kind === 'idle_action'"
          :value="idleAction(values)"
          :options="idleOptions(values)"
          :consistent-menu-width="false"
          :disabled="disabled || field.read_only || !enabled(field.key)"
          :aria-label="field.label"
          @update:value="(value) => change(field, value)"
        />
        <WaitingSceneEditor
          v-else-if="field.kind === 'waiting_scene'"
          :field="field"
          :value="values[field.key] ?? field.default"
          :disabled="disabled || field.read_only || !enabled(field.key)"
          @update:value="(value) => change(field, value)"
        />
        <n-input-number
          v-else-if="['integer', 'number'].includes(field.kind)"
          :value="values[field.key] ?? field.default"
          :min="field.min"
          :max="field.max"
          :precision="field.kind === 'integer' ? 0 : undefined"
          :disabled="disabled || field.read_only || !enabled(field.key)"
          :aria-label="field.label"
          @update:value="(value) => change(field, value)"
        />
        <n-switch
          v-else-if="field.kind === 'boolean'"
          :value="values[field.key] ?? field.default"
          :disabled="disabled || field.read_only || !enabled(field.key)"
          :aria-label="field.label"
          @update:value="(value) => change(field, value)"
        />
        <n-select
          v-else-if="field.kind === 'select'"
          :filterable="field.key === 'maa_conn_preset'"
          :tag="field.key === 'maa_conn_preset'"
          :value="values[field.key] ?? field.default"
          :options="options(field)"
          :consistent-menu-width="false"
          :disabled="disabled || field.read_only || !enabled(field.key)"
          :aria-label="field.label"
          @update:value="(value) => change(field, value)"
        />
        <n-input-group v-else>
          <n-input
            :value="values[field.key] ?? field.default"
            :type="field.kind === 'password' ? 'password' : 'text'"
            show-password-on="click"
            :placeholder="`请输入${field.label}`"
            :disabled="disabled || field.read_only || !enabled(field.key)"
            :aria-label="field.label"
            @update:value="(value) => change(field, value)"
          />
          <n-button
            v-if="['directory', 'file'].includes(field.kind)"
            :disabled="disabled || field.read_only || !enabled(field.key)"
            :data-tip="`选择${field.label}`"
            :aria-label="`选择${field.label}`"
            @click="emit('browse', field.key)"
            ><template #icon
              ><n-icon><folder-icon /></n-icon></template
          ></n-button>
        </n-input-group>
      </SettingsRow>
    </SettingsGroup>
  </div>
</template>

<style scoped>
.common-settings {
  container-type: inline-size;
}
.settings-toolbar {
  display: grid;
  grid-template-columns: 1fr minmax(160px, 30%);
  gap: 12px;
  align-items: center;
  margin-bottom: 20px;
}
.categories {
  display: flex;
  gap: 4px;
}
.n-input-group :deep(.n-input) {
  min-width: 0;
  flex: 1;
}
@container (max-width: 640px) {
  .settings-toolbar {
    grid-template-columns: minmax(0, 1fr);
  }
  .categories {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(94px, 1fr));
  }
}
@container (max-width: 390px) {
  .categories {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
</style>
