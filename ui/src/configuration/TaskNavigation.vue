<script setup>
import { tipProps } from '@/utils/hoverTips'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import WarningOutline from '@vicons/ionicons5/es/WarningOutline'
import { useGameDay } from '@/composables/gameWeekday'
import { useConfigStore } from '@/stores/config'
import { useGuiStore } from '@/stores/gui'
import { configurationTasks, taskGroups } from './catalog'
import { configurationIcons } from './icons'
import { orderNavigation } from './navigationOrder'
import { setTaskEnabled, taskIssues, taskState, taskSummary, taskTiming } from './taskState'

// 任务配置右侧的任务导航：按调度器执行任务的节奏分组列出每项任务。每一行是任务名和一行说明，
// 可启停的任务在右侧显示开关，缺少前提条件时说明换成问题。点击任务名时页面滚到那项任务，
// 高亮跟随页面中当前看到的任务（active），没有传入时按地址决定。
// embedded 时（任务配置与设置合为一页）导航不自己滚动，与设置的导航上下相接，由外层一起滚动。
const props = defineProps({
  context: { type: Object, default: () => ({}) },
  active: { type: String, default: '' },
  embedded: Boolean
})
const emit = defineEmits(['select'])
const config = useConfigStore()
const gui = useGuiStore()
const { time: gameTime } = useGameDay()

// 分组和任务按 gui.yml 中保存的顺序排列，没有保存时按默认顺序。
const groups = computed(() =>
  orderNavigation(taskGroups, configurationTasks, gui.taskNavigationOrder).map((group) => ({
    ...group,
    items: group.items.map((task) => {
      const state = taskState(config, task.id)
      const issue = taskIssues(config, task.id, props.context)[0]?.text ?? ''
      return {
        task,
        state,
        issue,
        off: state.switchable && !state.enabled,
        description:
          issue ||
          taskSummary(config, task.id, gameTime.value) ||
          taskTiming(config, task.id).cadence
      }
    })
  }))
)

// 当前任务不在导航的可见范围内时滚到导航中间，例如从侧栏快捷入口直接打开空闲长任务，
// 或在左侧一直往下滚；已经能看到时不滚动，点击导航中的任务不会让列表跳动。
const route = useRoute()
const root = ref(null)
const activeId = computed(
  () => props.active || configurationTasks.find((task) => task.to === route.path)?.id || ''
)

function revealActive() {
  const row = root.value?.querySelector?.('.task-nav-row--active')
  const container = props.embedded ? root.value?.parentElement : root.value
  if (!row || !container) return
  const box = container.getBoundingClientRect()
  const rect = row.getBoundingClientRect()
  if (rect.top >= box.top && rect.bottom <= box.bottom) return
  const scale = box.height / container.clientHeight || 1
  container.scrollTop += (rect.top + rect.height / 2 - (box.top + box.height / 2)) / scale
}

watch(activeId, () => nextTick(revealActive), { immediate: true })

// 导航不显示滚动条；上方或下方还有任务时，那一边淡出，提示可以继续滚动。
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
    class="task-nav"
    :class="{ 'task-nav--up': fadeUp, 'task-nav--down': fadeDown, 'task-nav--embedded': embedded }"
    aria-label="任务"
    @scroll.passive="syncFade"
  >
    <section
      v-for="group in groups"
      :key="group.id"
      class="task-nav-group"
      :aria-labelledby="`task-nav-${group.id}`"
    >
      <h2 :id="`task-nav-${group.id}`" class="task-nav-heading">{{ group.title }}</h2>
      <ul class="task-nav-list">
        <li
          v-for="item in group.items"
          :key="item.task.id"
          class="task-nav-row"
          :class="{
            'task-nav-row--active': activeId === item.task.id,
            'task-nav-row--off': item.off
          }"
          :data-task-nav="item.task.id"
        >
          <SessionLink
            :to="item.task.to"
            match-hash
            exact-active-class="is-active"
            class="task-nav-link"
            :data-tip="
              item.description ? `${item.task.title}：${item.description}` : item.task.title
            "
            @click.exact="emit('select', item.task.id)"
          >
            <span class="task-nav-icon" aria-hidden="true">
              <n-icon :component="configurationIcons[item.task.id]" />
            </span>
            <span class="task-nav-text">
              <span class="task-nav-label">{{ item.task.title }}</span>
              <span
                v-if="item.description"
                class="task-nav-description"
                :class="{ 'task-nav-description--issue': item.issue }"
              >
                <n-icon v-if="item.issue" :component="WarningOutline" aria-hidden="true" />
                {{ item.description }}
              </span>
            </span>
          </SessionLink>
          <div class="task-nav-toggle">
            <n-switch
              v-if="item.state.switchable"
              size="small"
              :value="item.state.enabled"
              :disabled="item.state.disabled"
              :aria-label="`启用${item.task.title}`"
              v-bind="tipProps(item.state.blockedReason || undefined)"
              @update:value="(value) => setTaskEnabled(config, item.task.id, value)"
            />
            <span v-else class="task-nav-fixed">{{ item.state.status }}</span>
          </div>
        </li>
      </ul>
    </section>
  </nav>
</template>

<style scoped>
/* 导航占满右侧一列，单独滚动但不显示滚动条；可以继续滚动的一边淡出。 */
.task-nav {
  --task-nav-fade-top: 0px;
  --task-nav-fade-bottom: 0px;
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
    #000 var(--task-nav-fade-top),
    #000 calc(100% - var(--task-nav-fade-bottom)),
    transparent
  );
}

.task-nav::-webkit-scrollbar {
  display: none;
}

.task-nav--embedded {
  flex: none;
  overflow: visible;
  mask-image: none;
}

.task-nav--up {
  --task-nav-fade-top: 18px;
}

.task-nav--down {
  --task-nav-fade-bottom: 18px;
}

.task-nav-group + .task-nav-group {
  margin-top: 10px;
}

.task-nav-heading {
  margin: 0;
  padding: 4px 10px;
  color: var(--mower-supporting-ink);
  font-size: 12px;
  font-weight: 600;
  line-height: 20px;
}

.task-nav-list {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 2px;
  margin: 0;
  padding: 0;
  list-style: none;
}

/* 一行：左边是图标、任务名和说明，右边是开关；整行的悬停和选中效果与应用侧栏一致。 */
.task-nav-row {
  display: flex;
  align-items: center;
  min-width: 0;
  border-radius: calc(10px * var(--mower-corner-scale));
  corner-shape: var(--mower-corner-shape);
}

.task-nav-row:hover {
  background: var(--mower-control-hover);
}

.task-nav-row--active,
.task-nav-row--active:hover {
  background: var(--mower-primary-block);
}

.task-nav-link {
  display: flex;
  flex: 1 1 auto;
  align-items: center;
  gap: 6px;
  box-sizing: border-box;
  min-width: 0;
  min-height: 48px;
  padding: 5px 4px 5px 4px;
  border-radius: inherit;
  color: var(--mower-text);
  text-decoration: none;
}

.task-nav-link:focus-visible {
  outline: 2px solid var(--mower-primary);
  outline-offset: -2px;
}

.task-nav-icon {
  display: flex;
  flex: 0 0 28px;
  align-items: center;
  justify-content: center;
  height: 20px;
  color: var(--mower-supporting-ink);
  font-size: 18px;
}

.task-nav-text {
  display: flex;
  flex: 1 1 auto;
  flex-direction: column;
  min-width: 0;
}

.task-nav-label {
  overflow: hidden;
  font-size: var(--task-nav-font-size, 14px);
  line-height: 20px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.task-nav-description {
  display: flex;
  align-items: center;
  gap: 3px;
  overflow: hidden;
  color: var(--mower-supporting-ink);
  font-size: 12px;
  font-weight: 400;
  line-height: 17px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.task-nav-description .n-icon {
  flex: none;
}

.task-nav-description--issue {
  color: var(--mower-warning-ink);
}

.task-nav-row--active .task-nav-icon,
.task-nav-row--active .task-nav-link {
  color: var(--mower-primary-ink);
  font-weight: 600;
}

.task-nav-row--off:not(.task-nav-row--active) .task-nav-link {
  color: var(--mower-supporting-ink);
}

.task-nav-row--off .task-nav-icon {
  opacity: 0.7;
}

.task-nav-toggle {
  display: flex;
  flex: none;
  align-items: center;
  justify-content: flex-end;
  padding: 0 8px 0 4px;
}

.task-nav-fixed {
  color: var(--mower-supporting-ink);
  font-size: 12px;
  white-space: nowrap;
}
</style>
