<script setup>
import {
  computed,
  nextTick,
  onActivated,
  onBeforeUnmount,
  onDeactivated,
  onMounted,
  ref,
  watch
} from 'vue'
import { useRoute, useRouter } from 'vue-router'
import ChevronForward from '@vicons/ionicons5/es/ChevronForward'
import SettingsOutline from '@vicons/ionicons5/es/SettingsOutline'
import SwapVerticalOutline from '@vicons/ionicons5/es/SwapVerticalOutline'
import CheckboxOutline from '@vicons/ionicons5/es/CheckboxOutline'
import WarningOutline from '@vicons/ionicons5/es/WarningOutline'
import { useConfigStore } from '@/stores/config'
import { useGuiStore } from '@/stores/gui'
import {
  SETTINGS_PATH,
  TASKS_PATH,
  configurationTasks,
  findSection,
  findTask,
  searchConfiguration,
  settingsGroups,
  settingsSections,
  taskGroups,
  updateAvailability
} from '@/configuration/catalog'
import { useConfigurationContext } from '@/configuration/context'
import { configurationIcons } from '@/configuration/icons'
import { orderNavigation } from '@/configuration/navigationOrder'
import NavigationOrderDialog from '@/configuration/NavigationOrderDialog.vue'
import NavigationResizer from '@/configuration/NavigationResizer.vue'
import { readinessIssues, setTaskEnabled, taskState, taskStatus } from '@/configuration/taskState'
import { useTaskPageScroll } from '@/configuration/taskPageScroll'
import {
  elementTop,
  highlightReveal,
  takeSearchFocus,
  watchSettingsAnchor
} from '@/configuration/searchFocus'
import { taskEditors } from '@/configuration/tasks'
import ConfigurationSearch from '@/configuration/ConfigurationSearch.vue'
import CrossPageResults from '@/configuration/CrossPageResults.vue'
import SettingsCategory from '@/configuration/SettingsCategory.vue'
import SettingsNavigation from '@/configuration/SettingsNavigation.vue'
import SettingsNote from '@/configuration/kit/SettingsNote.vue'
import MaaSection from '@/configuration/sections/MaaSection.vue'
import TaskEditorLoading from '@/configuration/TaskEditorLoading.vue'
import TaskNavigation from '@/configuration/TaskNavigation.vue'
import TaskPanel from '@/configuration/TaskPanel.vue'
import { sessionLocation } from '@/utils/sessionNavigation'
import '@/styles/settings.css'

// 任务配置：每项任务是一页，按右侧导航的顺序上下相连，可以一直滚动下去；滚轮不在任务开头停顿。
// 设置 → 界面中开启“任务配置与设置合为一页”后，最后一项任务之后接着显示设置的各个分类，
// 导航同时列出两部分，/tasks/<任务> 和 /settings/<分类> 都打开这一页（见 pages/Configuration.vue）。
// 地址跟随当前看到的任务或分类；/tasks 回到这个浏览器中上次看到的位置，第一次从导航中排在最前的任务开始。
// 导航和页面的顺序可以自定义，导航宽度可以拖动调整，都保存在 gui.yml。
// 内容区较窄时不显示右侧导航，页面顶部改用任务选择。
defineOptions({ name: 'TaskConfigPage' })

const route = useRoute()
const router = useRouter()
const config = useConfigStore()
const gui = useGuiStore()
const context = useConfigurationContext()

const combined = computed(() => gui.configurationLayout === 'combined')
const orderedGroups = computed(() =>
  orderNavigation(taskGroups, configurationTasks, gui.taskNavigationOrder)
)
const defaultGroups = orderNavigation(taskGroups, configurationTasks)
const tasks = computed(() => orderedGroups.value.flatMap((group) => group.items))
// 合为一页时排在任务后面的设置分类。
const settingsOrderedGroups = computed(() =>
  combined.value
    ? orderNavigation(settingsGroups, settingsSections, gui.settingsNavigationOrder)
    : []
)
const defaultSettingsGroups = orderNavigation(settingsGroups, settingsSections)
const settingsEntries = computed(() => settingsOrderedGroups.value.flatMap((group) => group.items))
const entries = computed(() => [...tasks.value, ...settingsEntries.value])
const findEntry = (id) => findTask(id) ?? (combined.value ? findSection(id) : null)

const orderEditing = ref(false)
const orderParts = computed(() => [
  { kind: 'tasks', label: '任务', groups: orderedGroups.value, defaultGroups },
  ...(combined.value
    ? [
        {
          kind: 'settings',
          label: '设置',
          groups: settingsOrderedGroups.value,
          defaultGroups: defaultSettingsGroups
        }
      ]
    : [])
])
// 右侧导航的宽度：拖动它的左边缘调整，保存在 gui.yml；没有保存时用页面的默认宽度。
const navigationWidth = computed(() =>
  gui.configurationNavigationWidth
    ? { '--configuration-nav-width': `${gui.configurationNavigationWidth}px` }
    : undefined
)

const pathIn = (path, base) => path === base || path.startsWith(`${base}/`)
const isTaskRoute = () => pathIn(route.path, TASKS_PATH)
const isSettingsRoute = () => pathIn(route.path, SETTINGS_PATH)
const isOwnPath = (path) =>
  pathIn(path, TASKS_PATH) || (combined.value && pathIn(path, SETTINGS_PATH))
const isOwnRoute = () => isOwnPath(route.path)

const entry = computed(() => {
  if (isTaskRoute()) return findTask(route.params.entry)?.id ?? ''
  if (combined.value && isSettingsRoute()) return findSection(route.params.entry)?.id ?? ''
  return ''
})
// 上次看到的位置（哪一项、在这一项中滚到多远）保存在这个浏览器中：停下滚动 0.4 秒后或离开本页时
// 记一次，只有一小段文字；下次打开 /tasks（合为一页时也包括 /settings）时回到那里。
// 第一次从导航中排在最前的任务开始。
const POSITION_KEY = 'mower-configuration-position'
function readPosition() {
  try {
    const value = JSON.parse(globalThis.localStorage?.getItem(POSITION_KEY) ?? 'null')
    return typeof value?.id === 'string'
      ? { id: value.id, offset: Number.isFinite(value.offset) ? value.offset : 0 }
      : null
  } catch {
    return null
  }
}
const saved = readPosition()
const lastTask = ref(findTask(saved?.id) ? saved.id : tasks.value[0].id)
const lastSetting = ref(findSection(saved?.id) ? saved.id : '')
// 地址没有指明一项时显示的一项：/tasks 是上次看到的任务，合为一页时 /settings 是上次看到的分类。
const fallbackEntry = () =>
  isTaskRoute() ? lastTask.value : lastSetting.value || settingsEntries.value[0]?.id
// 当前看到的任务或设置分类：导航的高亮和地址都跟随它。
const current = ref(entry.value || fallbackEntry())
// 合为一页时正在看设置部分：右上角的入口换成回到任务。
const inSettingsPart = computed(() => combined.value && Boolean(findSection(current.value)))
// 编辑器和设置在接近可见区域时才挂载，之后保持挂载，切换后草稿仍在。
const mounted = ref([current.value])

function remember(id) {
  if (findTask(id)) lastTask.value = id
  else if (findSection(id)) lastSetting.value = id
}

// 开启了 MAA 自动检查更新时，合为一页后 MAA 分类在打开页面时就加载，与设置页相同。
const autoMaaUpdates = computed(
  () =>
    combined.value &&
    updateAvailability(context.value, 'MAA').editable &&
    Boolean(
      config.maa_auto_check_update ||
      config.maa_resource_auto_check_update ||
      config.maa_auto_update ||
      config.maa_resource_auto_update
    )
)
const settingLoaded = (id) => mounted.value.includes(id) || (id === 'maa' && autoMaaUpdates.value)

const pages = computed(() =>
  tasks.value.map((task) => ({
    task,
    group: taskGroups.find((group) => group.id === task.group),
    state: taskState(config, task.id),
    status: taskStatus(config, task.id, context.value)
  }))
)
const readiness = computed(() => readinessIssues(config, context.value))

const query = ref('')
const searching = computed(() => Boolean(query.value.trim()))
const matches = computed(() => searchConfiguration(query.value, context.value))
const taskMatches = computed(() =>
  matches.value.filter((match) => match.kind === 'task').map((match) => findTask(match.id))
)
const otherMatches = computed(() => matches.value.filter((match) => match.kind !== 'task'))
const groupTitle = (id) => taskGroups.find((item) => item.id === id)?.title ?? ''

const taskOptions = computed(() =>
  [...orderedGroups.value, ...settingsOrderedGroups.value].map((item) => ({
    type: 'group',
    key: item.id,
    label: item.title,
    children: item.items.map((option) => ({ label: option.title, value: option.id }))
  }))
)

// ---------- 连续页面：每一项的位置、平滑定位和当前项 ----------
const scroller = ref(null)
const sections = new Map()
let observer
const sectionRef = (id) => (element) => {
  const node = element?.$el ?? element
  const previous = sections.get(id)
  if (previous && previous !== node) observer?.unobserve(previous)
  if (node) {
    sections.set(id, node)
    if (node.nodeType === 1) observer?.observe(node)
  } else sections.delete(id)
}
const sectionTop = (id) => sections.get(id)?.offsetTop ?? 0
// 当前项的标题固定在顶部时占的高度：判断当前项和定位分组时都从标题下方算起。
const stickyHeight = (id = current.value) =>
  sections.get(id)?.querySelector?.('.task-page-header, .settings-category-header')?.offsetHeight ??
  0

const pageScroll = useTaskPageScroll({ scroller })

function mount(id) {
  if (id && !mounted.value.includes(id)) mounted.value.push(id)
}

// 正在滚向的项：滚动途中导航保持高亮这一项，地址也不随途经的项变化。
let revealing = null

function revealPosition(target, smooth) {
  revealing = target
  clearTimeout(addressTimer)
  nextTick(() => {
    if (revealing !== target) return
    pageScroll.scrollTo(target, {
      smooth,
      done(interrupted) {
        if (revealing !== target) return
        revealing = null
        if (interrupted) onScroll()
      }
    })
  })
}

function reveal(id, { smooth = true } = {}) {
  const target = findEntry(id)
  if (!target) return
  cancelGroupReveal()
  mount(target.id)
  current.value = target.id
  remember(target.id)
  revealPosition(() => sectionTop(target.id), smooth)
}

let cancelGroupReveal = () => {}

function revealGroup(id, hash) {
  reveal(id, { smooth: false })
  const focus = takeSearchFocus(`${route.path}${hash}`)
  let cancelled = false
  let stopWatching
  let clearHighlight
  let revealTimer
  cancelGroupReveal = () => {
    cancelled = true
    stopWatching?.()
    clearTimeout(revealTimer)
    clearHighlight?.()
  }
  nextTick(() => {
    const root = sections.get(id)
    if (cancelled || !root) return
    stopWatching = watchSettingsAnchor(root, hash, (target) => {
      const element = scroller.value
      if (!element || searching.value) return
      const { scrollTarget, clear } = highlightReveal(target, focus)
      revealPosition(() => elementTop(element, scrollTarget) - stickyHeight(id) - 16, true)
      clearHighlight = clear
      revealTimer = setTimeout(clear, 2400)
    })
  })
}

function open(id) {
  const target = findEntry(id)
  if (!target) return
  query.value = ''
  reveal(target.id)
  if (target.id !== entry.value || route.hash)
    router.push(sessionLocation(router.resolve(target.to), route))
}

let spyFrame = 0
let addressTimer = 0

watch(searching, (active) => {
  if (active) clearTimeout(addressTimer)
})

function onScroll() {
  if (!spyFrame && globalThis.requestAnimationFrame) spyFrame = requestAnimationFrame(updateCurrent)
  clearTimeout(positionTimer)
  positionTimer = setTimeout(writePosition, 400)
}

// 当前看到的位置：哪一项，在这一项中滚到多远；正在滚向某一项时是那一项的开头。
function viewedPosition() {
  const element = scroller.value
  if (!element || searching.value) return null
  const offset = revealing ? 0 : Math.round(element.scrollTop - sectionTop(current.value))
  return { id: current.value, offset }
}

let positionTimer = 0
function writePosition() {
  const position = isOwnRoute() ? viewedPosition() : null
  if (!position) return
  try {
    globalThis.localStorage?.setItem(POSITION_KEY, JSON.stringify(position))
  } catch {
    // 浏览器不允许保存时只在本次打开期间记住位置。
  }
}

// 固定标题下方所在的一项就是当前项；停下片刻后地址换成这一项，不增加历史记录。
function updateCurrent() {
  spyFrame = 0
  const element = scroller.value
  if (!element || !isOwnRoute() || revealing || searching.value) return
  const probe = element.scrollTop + stickyHeight() + 8
  let id = entries.value[0].id
  for (const item of entries.value) {
    if (sectionTop(item.id) <= probe) id = item.id
    else break
  }
  if (id === current.value) return
  current.value = id
  remember(id)
  clearTimeout(addressTimer)
  addressTimer = setTimeout(() => {
    const target = findEntry(current.value)
    if (target && isOwnRoute() && entry.value !== current.value) {
      router.replace(sessionLocation(router.resolve(target.to), route))
    }
  }, 220)
}

// /tasks 没有指明任务时换成上次查看的任务的地址；合为一页时 /settings 换成上次查看的分类。
function settle() {
  if (!isOwnRoute()) return
  if (!entry.value) {
    const target = findEntry(fallbackEntry())
    if (target) router.replace(sessionLocation(router.resolve(target.to), route))
    return
  }
  remember(entry.value)
}

// 地址改变：侧栏快捷入口、导航、搜索结果或连接菜单。滚动更新地址时保留当前位置。
watch(
  () => [route.params, route.hash],
  () => {
    if (!isOwnRoute()) return
    const wasSearching = searching.value
    query.value = ''
    settle()
    if (!entry.value) return
    if (route.hash && findSection(entry.value)) revealGroup(entry.value, route.hash)
    else if (wasSearching || entry.value !== current.value) reveal(entry.value)
  }
)
settle()

onMounted(() => {
  if (typeof IntersectionObserver !== 'undefined' && scroller.value) {
    observer = new IntersectionObserver(
      (records) => {
        for (const record of records) {
          if (!record.isIntersecting) continue
          mount(record.target.dataset.taskPage || record.target.dataset.settingsSection)
        }
      },
      { root: scroller.value, rootMargin: '100% 0px 100% 0px' }
    )
    for (const element of sections.values()) observer.observe(element)
  }
  if (route.hash && entry.value && findSection(entry.value)) revealGroup(entry.value, route.hash)
  else if (saved?.id === current.value && saved.offset) {
    mount(current.value)
    const id = current.value
    revealPosition(() => sectionTop(id) + saved.offset, false)
  } else reveal(current.value, { smooth: false })
})

// 离开本页时页面被缓存，滚动区域暂时移出文档，回来时滚动位置会归零。离开前（页面还在文档中）
// 记下当前项和在这一项中滚到的位置：回来时地址仍是这一项就回到原处，地址换成了别的项
// （例如侧栏快捷入口）就直接显示那一项。合为一页时在任务和设置之间切换地址不算离开。
let leftAt = null
let returning = false
const removeLeaveGuard = router.beforeEach((to, from) => {
  if (!isOwnPath(from.path) || isOwnPath(to.path)) return
  // 正在滚向某一项时离开，回来时停在那一项的开头。
  leftAt = viewedPosition()
  writePosition()
})
onDeactivated(() => {
  returning = true
  cancelGroupReveal()
  revealing = null
  pageScroll.interrupt()
  clearTimeout(addressTimer)
})
onActivated(() => {
  if (!returning) return
  returning = false
  query.value = ''
  settle()
  const id = entry.value || fallbackEntry()
  if (route.hash && entry.value && findSection(id)) revealGroup(id, route.hash)
  else if (id === current.value && leftAt?.id === id)
    revealPosition(() => sectionTop(id) + leftAt.offset, false)
  else reveal(id, { smooth: false })
})
onBeforeUnmount(() => {
  removeLeaveGuard()
  clearTimeout(positionTimer)
  observer?.disconnect()
  cancelGroupReveal()
  revealing = null
  pageScroll.dispose()
  clearTimeout(addressTimer)
  if (spyFrame) cancelAnimationFrame(spyFrame)
})
</script>

<template>
  <div class="task-config settings-page" :class="{ 'task-config--combined': combined }">
    <div class="task-config-narrow">
      <n-select
        class="task-config-picker"
        :value="current"
        :options="taskOptions"
        :consistent-menu-width="false"
        aria-label="选择任务"
        @update:value="open"
      />
      <ConfigurationSearch
        v-model="query"
        class="task-config-search"
        placeholder="搜索任务或设置"
        @keydown.esc="query = ''"
      />
      <button
        v-if="inSettingsPart"
        type="button"
        class="task-config-settings task-config-order"
        aria-label="任务配置"
        title="回到任务"
        @click="open(lastTask)"
      >
        <n-icon :component="CheckboxOutline" aria-hidden="true" />
      </button>
      <SessionLink
        v-else
        :to="SETTINGS_PATH"
        class="task-config-settings"
        aria-label="设置"
        title="设置"
      >
        <n-icon :component="SettingsOutline" aria-hidden="true" />
      </SessionLink>
      <SettingsNote
        v-for="item in readiness"
        :key="item.id"
        type="warning"
        class="task-config-readiness"
      >
        {{ item.text }}
        <template #action>
          <SessionLink :to="item.action.to" class="settings-link task-config-action">
            {{ item.action.label }}
            <n-icon :component="ChevronForward" :size="13" aria-hidden="true" />
          </SessionLink>
        </template>
      </SettingsNote>
    </div>
    <div
      ref="scroller"
      class="task-config-main"
      @scroll.passive="onScroll"
      @pointerdown="pageScroll.interrupt"
      @keydown="pageScroll.interrupt"
    >
      <div class="task-config-inner">
        <div v-if="searching" class="task-config-results">
          <ul v-if="taskMatches.length" class="task-config-result-list" aria-label="任务">
            <li v-for="match in taskMatches" :key="match.id">
              <button type="button" class="task-config-result" @click="open(match.id)">
                <span class="task-config-result-title">{{ match.title }}</span>
                <span class="task-config-result-place">{{ groupTitle(match.group) }}</span>
                <span class="task-config-result-text">{{ match.description }}</span>
              </button>
            </li>
          </ul>
          <p v-if="!taskMatches.length && !otherMatches.length" class="task-config-empty">
            没有找到与“{{ query.trim() }}”相关的任务或设置。
          </p>
          <CrossPageResults title="设置中的结果" :results="otherMatches" />
        </div>

        <div v-show="!searching" class="task-config-stream">
          <section
            v-for="page in pages"
            :key="page.task.id"
            :ref="sectionRef(page.task.id)"
            class="task-page"
            :class="{ 'task-page--current': current === page.task.id }"
            :data-task-page="page.task.id"
            :aria-labelledby="`task-page-${page.task.id}`"
          >
            <header class="task-page-header">
              <span
                class="task-page-icon"
                :class="{ 'task-page-icon--off': page.state.switchable && !page.state.enabled }"
                aria-hidden="true"
              >
                <n-icon :component="configurationIcons[page.task.id]" :size="22" />
              </span>
              <div class="task-page-titles">
                <div class="task-page-title-row">
                  <h2 :id="`task-page-${page.task.id}`" class="task-page-title">
                    {{ page.task.title }}
                  </h2>
                  <button
                    v-if="page.state.switchable"
                    type="button"
                    role="switch"
                    class="task-page-status"
                    :class="`task-page-status--${page.status.tone}`"
                    :data-task-state="page.status.tone"
                    :aria-label="`启用${page.task.title}`"
                    :aria-checked="page.state.enabled"
                    :aria-describedby="
                      page.status.tone === 'attention'
                        ? `task-page-status-${page.task.id}`
                        : undefined
                    "
                    :disabled="page.state.disabled"
                    :title="page.state.blockedReason || undefined"
                    @click="setTaskEnabled(config, page.task.id, !page.state.enabled)"
                  >
                    <span :id="`task-page-status-${page.task.id}`">{{ page.status.label }}</span>
                  </button>
                  <span v-else class="task-page-status" data-task-state="fixed">
                    {{ page.status.label }}
                  </span>
                </div>
                <p class="task-page-group">{{ page.group.title }} · {{ page.group.rhythm }}</p>
              </div>
            </header>
            <TaskPanel :task="page.task.id" :context="context">
              <component :is="taskEditors[page.task.id]" v-if="mounted.includes(page.task.id)" />
              <TaskEditorLoading v-else />
            </TaskPanel>
          </section>
          <!-- 合为一页时，最后一项任务之后接着显示设置的各个分类。 -->
          <template v-if="combined">
            <h2 class="task-config-part">设置</h2>
            <SettingsCategory
              v-for="section in settingsEntries"
              :key="section.id"
              :ref="sectionRef(section.id)"
              :section="section"
              :context="context"
              :deferred="!settingLoaded(section.id)"
            >
              <MaaSection v-if="section.id === 'maa'" :eager-updates="autoMaaUpdates" />
            </SettingsCategory>
          </template>
        </div>
      </div>
    </div>

    <aside class="task-config-aside" :style="navigationWidth">
      <NavigationResizer />
      <div class="task-config-aside-head">
        <ConfigurationSearch
          v-model="query"
          class="task-config-aside-search"
          placeholder="搜索任务或设置"
          @keydown.esc="query = ''"
        />
        <button
          type="button"
          class="task-config-settings task-config-order"
          :aria-label="combined ? '调整任务与设置分类的顺序' : '调整任务顺序'"
          :title="combined ? '调整任务与设置分类的顺序' : '调整任务顺序'"
          @click="orderEditing = true"
        >
          <n-icon :component="SwapVerticalOutline" aria-hidden="true" />
        </button>
        <!-- 合为一页时看到设置部分，这里换成回到任务的按钮。 -->
        <button
          v-if="inSettingsPart"
          type="button"
          class="task-config-settings task-config-order"
          aria-label="任务配置"
          title="回到任务"
          @click="open(lastTask)"
        >
          <n-icon :component="CheckboxOutline" aria-hidden="true" />
        </button>
        <SessionLink
          v-else
          :to="SETTINGS_PATH"
          class="task-config-settings"
          aria-label="设置"
          title="设置"
        >
          <n-icon :component="SettingsOutline" aria-hidden="true" />
        </SessionLink>
      </div>
      <SessionLink
        v-for="item in readiness"
        :key="item.id"
        :to="item.action.to"
        class="task-config-alert"
      >
        <n-icon :component="WarningOutline" :size="15" aria-hidden="true" />
        <span class="task-config-alert-text">{{ item.text }}</span>
        <span class="task-config-alert-action">{{ item.action.label }}</span>
      </SessionLink>
      <div class="task-config-navs" :class="{ 'task-config-navs--combined': combined }">
        <TaskNavigation
          :context="context"
          :active="current"
          :embedded="combined"
          @select="reveal"
        />
        <SettingsNavigation
          v-if="combined"
          :context="context"
          :active="current"
          embedded
          @select="reveal"
        />
      </div>
    </aside>
    <NavigationOrderDialog
      v-model:show="orderEditing"
      :title="combined ? '调整任务与设置分类的顺序' : '调整任务顺序'"
      :parts="orderParts"
    />
  </div>
</template>

<style scoped>
/* 页面正好占满内容区，整页不滚动：左侧连续的任务页单独滚动，右侧导航贴着窗口右边、占满高度。 */
.task-config {
  --task-config-inline: 32px;
  --settings-page-inline: var(--task-config-inline);
  display: grid;
  grid-template: auto minmax(0, 1fr) / minmax(0, 1fr) auto;
  flex: 1 1 0;
  align-self: stretch;
  width: 100%;
  min-height: 0;
}

/* 始终为滚动条留出位置：内容变高或变矮时滚动条出现、消失，页面宽度不跟着跳动。 */
.task-config-main {
  grid-area: 2 / 1;
  min-width: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
  scrollbar-gutter: stable;
  container: task-pages / size;
}

.task-config-inner {
  position: relative;
  box-sizing: border-box;
  max-width: calc(900px + 2 * var(--task-config-inline));
  margin: 0 auto;
  padding: 0 var(--task-config-inline);
}

.task-config-aside {
  position: relative;
  grid-area: 1 / 2 / 3;
  display: flex;
  flex-direction: column;
  width: min(var(--configuration-nav-width, 264px), 45cqw);
  min-width: 0;
  min-height: 0;
  border-left: 1px solid var(--settings-border);
}

/* 导航顶部：搜索和设置入口，下面是让任务无法执行的问题。 */
.task-config-aside-head {
  display: flex;
  align-items: center;
  gap: 4px;
  padding: 14px 12px 4px 16px;
}

.task-config-aside-search {
  flex: 1 1 auto;
  min-width: 0;
}

.task-config-aside-head :deep(.configuration-search),
.task-config-narrow :deep(.configuration-search) {
  margin-bottom: 0;
}

.task-config-settings {
  display: inline-grid;
  flex: none;
  place-items: center;
  width: 34px;
  height: 34px;
  border-radius: 50%;
  color: var(--mower-text);
  font-size: 16px;
  text-decoration: none;
}

.task-config-settings:hover,
.task-config-settings:focus-visible {
  background: var(--mower-control-hover);
}

.task-config-order {
  padding: 0;
  border: 0;
  background: transparent;
  cursor: pointer;
}

/* 导航区：分开时只有任务导航，自己滚动；合为一页时任务和设置两份导航上下相接，一起滚动。 */
.task-config-navs {
  display: flex;
  flex: 1 1 auto;
  flex-direction: column;
  min-height: 0;
}

.task-config-navs--combined {
  overflow-x: hidden;
  overflow-y: auto;
  scrollbar-width: none;
}

.task-config-navs--combined::-webkit-scrollbar {
  display: none;
}

.task-config-alert {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr);
  gap: 2px 6px;
  margin: 8px 12px 0 16px;
  padding: 8px 10px;
  border-radius: var(--settings-radius-small, 8px);
  corner-shape: var(--mower-corner-shape);
  background: var(--mower-warning-block);
  color: var(--mower-text);
  font-size: 12.5px;
  line-height: 18px;
  text-decoration: none;
}

.task-config-alert .n-icon {
  margin-top: 1px;
  color: var(--mower-warning-text);
}

.task-config-alert-action {
  grid-column: 2;
  color: var(--mower-warning-text);
  font-weight: 600;
}

/* 每项任务是一页，页与页之间以细线分隔。 */
.task-page {
  position: relative;
  box-sizing: border-box;
  padding-bottom: 56px;
}

.task-page + .task-page {
  border-top: 1px solid var(--settings-border);
}

/* 每项任务按内容的高度排列；最后一项至少占满一屏，导航点到它时也能滚到它的开头。 */
.task-config-stream > :last-child {
  box-sizing: border-box;
  min-height: 100cqh;
}

/* 合为一页时，任务之后是“设置”这一部分的标题和设置的各个分类，分类之间以细线分隔。 */
.task-config-part {
  margin: 0 calc(-1 * var(--task-config-inline));
  padding: 28px var(--task-config-inline) 4px;
  border-top: 1px solid var(--settings-border);
  color: var(--mower-text-muted);
  font-size: 13px;
  font-weight: 600;
  line-height: 20px;
}

.task-config-stream > .settings-category {
  padding-bottom: 48px;
}

.task-config-stream > .settings-category + .settings-category {
  border-top: 1px solid var(--settings-border);
}

/* 任务标题固定在这一页的顶部，滚到下一项任务时被下一页的标题顶走。 */
.task-page-header {
  position: sticky;
  top: 0;
  z-index: 5;
  display: flex;
  align-items: center;
  gap: 12px;
  margin: 0 calc(-1 * var(--task-config-inline)) 4px;
  padding: 22px var(--task-config-inline) 14px;
  background: var(--settings-backdrop);
}

.task-page-icon {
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

.task-page-icon--off {
  background: var(--mower-control-surface);
  color: var(--mower-text-muted);
}

.task-page-titles {
  min-width: 0;
}

.task-page-title-row {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.task-page-title {
  margin: 0;
  overflow: hidden;
  font-size: 22px;
  font-weight: 650;
  letter-spacing: -0.01em;
  line-height: 30px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* 状态标签：已启用为绿色，需要处理为橙色，未启用和没有开关的任务为灰色。 */
.task-page-status {
  flex: none;
  padding: 0 8px;
  border-radius: 999px;
  background: var(--mower-control-surface);
  color: var(--mower-text-muted);
  font-size: 12px;
  font-weight: 500;
  line-height: 20px;
  white-space: nowrap;
}

.task-page-status--on {
  background: var(--mower-success-block);
  color: var(--mower-success-text);
}

.task-page-status--attention {
  background: var(--mower-warning-block);
  color: var(--mower-warning-text);
}

button.task-page-status {
  border: 0;
  font-family: inherit;
}

button.task-page-status:enabled {
  cursor: pointer;
}

button.task-page-status:enabled:hover {
  box-shadow: inset 0 0 0 1px currentColor;
}

button.task-page-status:focus-visible {
  outline: 2px solid currentColor;
  outline-offset: 2px;
}

.task-page-group {
  margin: 0;
  color: var(--mower-text-muted);
  font-size: 12.5px;
  line-height: 18px;
}

/* 较窄时才出现的顶部工具条。 */
.task-config-narrow {
  grid-area: 1 / 1;
  display: none;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  padding: 10px var(--task-config-inline);
}

.task-config-picker {
  flex: 0 1 180px;
}

.task-config-search {
  flex: 1 1 160px;
  min-width: 0;
}

.task-config-readiness {
  flex: 1 1 100%;
}

.task-config-action {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  font-weight: 600;
  white-space: nowrap;
}

.task-config-results {
  padding: 22px 0 40px;
}

.task-config-result-list {
  display: grid;
  gap: 2px;
  margin: 0 0 20px;
  padding: 0;
  list-style: none;
}

.task-config-result {
  display: grid;
  grid-template-columns: auto 1fr;
  gap: 2px 10px;
  width: 100%;
  padding: 10px 12px;
  border: 0;
  border-radius: var(--settings-radius);
  corner-shape: var(--mower-corner-shape);
  background: transparent;
  color: inherit;
  font: inherit;
  text-align: left;
  cursor: pointer;
}

.task-config-result:hover {
  background: var(--mower-control-hover);
}

.task-config-result-title {
  font-weight: 600;
}

.task-config-result-place {
  color: var(--mower-text-muted);
  font-size: 12px;
  line-height: 22px;
}

.task-config-result-text {
  grid-column: 1 / -1;
  color: var(--mower-text-muted);
  font-size: 12.5px;
}

.task-config-empty {
  color: var(--mower-text-muted);
}

/* 常见的笔记本窗口中收窄右侧导航；更窄时放不下，改用顶部的任务选择和标题旁的开关。 */
@container main-content (max-width: 1000px) {
  .task-config {
    --task-config-inline: 20px;
  }

  .task-config-aside {
    --task-nav-font-size: 13px;
    width: min(var(--configuration-nav-width, 236px), 45cqw);
  }
}

@container main-content (max-width: 760px) {
  .task-config-aside {
    display: none;
  }

  .task-config-narrow {
    display: flex;
  }
}

@container main-content (max-width: 720px) {
  .task-config {
    --task-config-inline: 14px;
  }

  .task-page-header {
    padding-top: 16px;
  }
}
</style>
