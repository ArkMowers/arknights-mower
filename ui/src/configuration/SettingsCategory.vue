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
        <n-icon :component="configurationIcons[section.id]" :size="22" />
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
/* 分类标题固定在这个分类的顶部，滚到下一个分类时被它的标题顶走。 */
.settings-category-header {
  position: sticky;
  top: 0;
  z-index: 5;
  display: flex;
  align-items: center;
  gap: 12px;
  margin: 0 calc(-1 * var(--settings-page-inline, 0px)) 8px;
  padding: 22px var(--settings-page-inline, 0px) 14px;
  background: var(--settings-backdrop);
}

.settings-category-icon {
  display: inline-grid;
  flex: none;
  place-items: center;
  width: 44px;
  height: 44px;
  border-radius: calc(12px * var(--mower-corner-scale));
  corner-shape: var(--mower-corner-shape);
  background: color-mix(in srgb, var(--mower-primary) 11%, transparent);
  color: var(--mower-primary);
}

.settings-category-heading {
  min-width: 0;
}

.settings-category-heading h2 {
  margin: 0;
  font-size: 22px;
  font-weight: 650;
  letter-spacing: -0.01em;
  line-height: 30px;
}

.settings-category-heading p {
  max-width: 68ch;
  margin: 0;
  color: var(--mower-text-muted);
  font-size: 12.5px;
  line-height: 18px;
  text-wrap: pretty;
}

.settings-category-note {
  margin-bottom: 24px;
}

.settings-category-body {
  gap: 0;
}

@container main-content (max-width: 720px) {
  .settings-category-header {
    padding-top: 16px;
  }
}
</style>
