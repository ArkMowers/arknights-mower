<script setup>
import { computed, inject, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import LockClosedOutline from '@vicons/ionicons5/es/LockClosedOutline'
import WarningOutline from '@vicons/ionicons5/es/WarningOutline'
import { useConfigStore } from '@/stores/config'
import { useResourceVersionStore } from '@/stores/resourceVersion'
import { useGuiStore } from '@/stores/gui'
import { configProfilesKey } from '@/composables/configProfiles'
import { settingsGroups, settingsSections } from './catalog'
import { configurationIcons } from './icons'
import { orderNavigation } from './navigationOrder'
import { sectionSummary, settingsAttention } from './settingsOverview'

// 设置右侧的分类导航：按用途分组列出每个分类。每一行是分类名和一行现状，例如已绑定的模拟器
// 或日常任务间隔；需要处理时这一行换成问题并标为橙色，由其他程序管理的分类带一把锁。
// 点击分类时页面滚到那个分类（select），高亮跟随页面中当前看到的分类（active）。
// embedded 时（任务配置与设置合为一页）导航接在任务导航下面，不自己滚动，由外层一起滚动。
const props = defineProps({
  context: { type: Object, default: () => ({}) },
  active: { type: String, default: '' },
  embedded: Boolean
})
const emit = defineEmits(['select'])
const config = useConfigStore()
const resources = useResourceVersionStore()
const gui = useGuiStore()
const profiles = inject(configProfilesKey, null)

const extras = computed(() => {
  const state = profiles?.state.value
  return {
    profileName: state?.profiles?.find((profile) => profile.id === state.active_id)?.name ?? '',
    resourceVersion: resources.info?.current_display ?? ''
  }
})

// 分组和分类按 gui.yml 中保存的顺序排列，没有保存时按默认顺序。
// 指针停在一行上时显示这个分类的完整现状；需要处理时显示问题的完整说明。
const groups = computed(() => {
  const attention = settingsAttention(config, props.context)
  return orderNavigation(settingsGroups, settingsSections, gui.settingsNavigationOrder).map(
    (group) => ({
      ...group,
      items: group.items.map((section) => {
        const summary = sectionSummary(section.id, config, props.context, extras.value)
        const issues = attention.filter((item) => item.section === section.id)
        return {
          section,
          tone: summary.tone,
          description: summary.lines[0] ?? '',
          detail: issues.map((item) => item.text).join('') || summary.lines.join('；')
        }
      })
    })
  )
})

// 当前分类不在导航的可见范围内时滚到导航中间；已经能看到时不滚动，点击时列表不会跳动。
const root = ref(null)

function revealActive() {
  const row = root.value?.querySelector?.('.settings-nav-row--active')
  const container = props.embedded ? root.value?.parentElement : root.value
  if (!row || !container) return
  const box = container.getBoundingClientRect()
  const rect = row.getBoundingClientRect()
  if (rect.top >= box.top && rect.bottom <= box.bottom) return
  const scale = box.height / container.clientHeight || 1
  container.scrollTop += (rect.top + rect.height / 2 - (box.top + box.height / 2)) / scale
}

watch(
  () => props.active,
  () => nextTick(revealActive),
  { immediate: true }
)

// 导航不显示滚动条；上方或下方还有分类时，那一边淡出，提示可以继续滚动。
const fadeUp = ref(false)
const fadeDown = ref(false)
let observer

function syncFade() {
  const container = root.value
  if (!container || props.embedded) {
    fadeUp.value = fadeDown.value = false
    return
  }
  fadeUp.value = container.scrollTop > 1
  fadeDown.value = container.scrollTop < container.scrollHeight - container.clientHeight - 1
}

onMounted(() => {
  syncFade()
  if (typeof ResizeObserver === 'undefined' || !root.value) return
  observer = new ResizeObserver(syncFade)
  observer.observe(root.value)
  if (root.value.firstElementChild) observer.observe(root.value.firstElementChild)
})
onBeforeUnmount(() => observer?.disconnect())
</script>

<template>
  <nav
    ref="root"
    class="settings-nav"
    :class="{
      'settings-nav--up': fadeUp,
      'settings-nav--down': fadeDown,
      'settings-nav--embedded': embedded
    }"
    aria-label="设置分类"
    @scroll.passive="syncFade"
  >
    <section
      v-for="group in groups"
      :key="group.id"
      class="settings-nav-group"
      :aria-labelledby="`settings-nav-${group.id}`"
    >
      <h2 :id="`settings-nav-${group.id}`" class="settings-nav-heading">{{ group.title }}</h2>
      <ul class="settings-nav-list">
        <li
          v-for="item in group.items"
          :key="item.section.id"
          class="settings-nav-row"
          :class="{
            'settings-nav-row--active': active === item.section.id,
            'settings-nav-row--off': item.tone === 'off'
          }"
          :data-settings-nav="item.section.id"
          :data-tone="item.tone"
        >
          <SessionLink
            :to="item.section.to"
            match-hash
            exact-active-class="is-active"
            class="settings-nav-link"
            :data-tip="item.detail ? `${item.section.title}：${item.detail}` : item.section.title"
            @click.exact="emit('select', item.section.id)"
          >
            <span class="settings-nav-icon" aria-hidden="true">
              <n-icon :component="configurationIcons[item.section.id]" />
            </span>
            <span class="settings-nav-text">
              <span class="settings-nav-label">
                {{ item.section.title }}
                <n-icon
                  v-if="item.tone === 'managed'"
                  :component="LockClosedOutline"
                  class="settings-nav-lock"
                  aria-label="由其他程序管理"
                />
              </span>
              <span
                v-if="item.description"
                class="settings-nav-description"
                :class="{ 'settings-nav-description--issue': item.tone === 'attention' }"
              >
                <n-icon
                  v-if="item.tone === 'attention'"
                  :component="WarningOutline"
                  aria-hidden="true"
                />
                {{ item.description }}
              </span>
            </span>
          </SessionLink>
        </li>
      </ul>
    </section>
  </nav>
</template>

<style scoped>
/* 导航占满右侧一列，单独滚动但不显示滚动条；可以继续滚动的一边淡出。外观与任务导航相同。 */
.settings-nav {
  --settings-nav-fade-top: 0px;
  --settings-nav-fade-bottom: 0px;
  flex: 1 1 auto;
  box-sizing: border-box;
  min-width: 0;
  min-height: 0;
  padding: 16px 10px;
  overflow-x: hidden;
  overflow-y: auto;
  scrollbar-width: none;
  mask-image: linear-gradient(
    to bottom,
    transparent,
    #000 var(--settings-nav-fade-top),
    #000 calc(100% - var(--settings-nav-fade-bottom)),
    transparent
  );
}

.settings-nav::-webkit-scrollbar {
  display: none;
}

.settings-nav--embedded {
  flex: none;
  padding-top: 0;
  overflow: visible;
  mask-image: none;
}

.settings-nav--up {
  --settings-nav-fade-top: 18px;
}

.settings-nav--down {
  --settings-nav-fade-bottom: 18px;
}

.settings-nav-group + .settings-nav-group {
  margin-top: 10px;
}

.settings-nav-heading {
  margin: 0;
  padding: 4px 10px;
  color: var(--mower-supporting-ink);
  font-size: 12px;
  font-weight: 600;
  line-height: 20px;
}

.settings-nav-list {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 2px;
  margin: 0;
  padding: 0;
  list-style: none;
}

/* 一行：图标、分类名和一行现状；整行的悬停和选中效果与应用侧栏一致。 */
.settings-nav-row {
  min-width: 0;
  border-radius: calc(10px * var(--mower-corner-scale));
  corner-shape: var(--mower-corner-shape);
}

.settings-nav-row:hover {
  background: var(--mower-control-hover);
}

.settings-nav-row--active,
.settings-nav-row--active:hover {
  background: var(--mower-primary-block);
}

.settings-nav-link {
  display: flex;
  align-items: center;
  gap: 6px;
  box-sizing: border-box;
  min-width: 0;
  min-height: 48px;
  padding: 5px 10px 5px 4px;
  border-radius: inherit;
  color: var(--mower-text);
  text-decoration: none;
}

.settings-nav-link:focus-visible {
  outline: 2px solid var(--mower-primary);
  outline-offset: -2px;
}

.settings-nav-icon {
  display: flex;
  flex: 0 0 28px;
  align-items: center;
  justify-content: center;
  height: 20px;
  color: var(--mower-supporting-ink);
  font-size: 18px;
}

.settings-nav-text {
  display: flex;
  flex: 1 1 auto;
  flex-direction: column;
  min-width: 0;
}

.settings-nav-label {
  display: flex;
  align-items: center;
  gap: 4px;
  min-width: 0;
  overflow: hidden;
  font-size: var(--settings-nav-font-size, 14px);
  line-height: 20px;
  white-space: nowrap;
}

.settings-nav-lock {
  flex: none;
  color: var(--mower-supporting-ink);
  font-size: 12px;
}

.settings-nav-description {
  display: block;
  overflow: hidden;
  color: var(--mower-supporting-ink);
  font-size: 12px;
  font-weight: 400;
  line-height: 17px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.settings-nav-description .n-icon {
  margin-right: 3px;
  vertical-align: -2px;
}

.settings-nav-description--issue {
  color: var(--mower-warning-ink);
}

.settings-nav-row--active .settings-nav-icon,
.settings-nav-row--active .settings-nav-link {
  color: var(--mower-primary-ink);
  font-weight: 600;
}

.settings-nav-row--off:not(.settings-nav-row--active) .settings-nav-icon {
  opacity: 0.7;
}
</style>
