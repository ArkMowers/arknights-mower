<script setup>
import { computed, useId } from 'vue'
import { sectionAvailability } from './catalog'
import { configurationIcons } from './icons'
import SettingsNote from './kit/SettingsNote.vue'
import TaskEditorLoading from './TaskEditorLoading.vue'
import DeviceSection from './sections/DeviceSection.vue'
import RunSection from './sections/RunSection.vue'
import NotificationSection from './sections/NotificationSection.vue'
import AccountsSection from './sections/AccountsSection.vue'
import NetworkSection from './sections/NetworkSection.vue'
import InterfaceSection from './sections/InterfaceSection.vue'
import UpdatesSection from './sections/UpdatesSection.vue'
import DataSection from './sections/DataSection.vue'
import AdvancedSection from './sections/AdvancedSection.vue'

// 设置页中的一个分类：标题说明这一类设置为谁、做什么，滚动时固定在这个分类的顶部；
// 由其他程序管理时先说明管理者，只有本实例能修改的内容才显示控件。
// deferred 时分类还没有接近可见区域，先显示占位，接近时再加载其中的设置。
const props = defineProps({
  section: { type: Object, required: true },
  context: { type: Object, required: true },
  deferred: Boolean
})

const sectionComponents = {
  device: DeviceSection,
  intervals: RunSection,
  'mower-notifications': NotificationSection,
  accounts: AccountsSection,
  network: NetworkSection,
  'mower-interface': InterfaceSection,
  'mower-updates': UpdatesSection,
  'mower-data': DataSection,
  runtime: AdvancedSection
}
const titleId = useId()
const availability = computed(() => sectionAvailability(props.section.id, props.context))
</script>

<template>
  <article
    class="settings-category settings-page"
    :data-settings-section="section.id"
    :aria-labelledby="titleId"
  >
    <header class="settings-category-header">
      <span class="settings-category-icon" aria-hidden="true">
        <n-icon :component="configurationIcons[section.id]" :size="28" />
      </span>
      <div class="settings-category-heading">
        <h2 :id="titleId">{{ section.title }}</h2>
        <p>{{ section.description }}</p>
      </div>
    </header>
    <SettingsNote v-if="availability.note" type="managed" class="settings-category-note">
      {{ availability.note }}
    </SettingsNote>
    <template v-if="availability.editable">
      <TaskEditorLoading v-if="deferred" label="正在加载设置" />
      <div v-else class="settings-category-body settings-card-grid">
        <slot><component :is="sectionComponents[section.id]" /></slot>
      </div>
    </template>
  </article>
</template>

<style scoped>
.settings-category-note {
  margin-bottom: 24px;
}

.settings-category-body {
  gap: 0;
}
</style>
