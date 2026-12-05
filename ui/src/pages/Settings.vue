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
import { onBeforeRouteLeave, useRoute, useRouter } from 'vue-router'
import CheckboxIcon from '@vicons/ionicons5/es/CheckboxOutline'
import SwapVerticalOutline from '@vicons/ionicons5/es/SwapVerticalOutline'
import ConfigurationSearch from '@/configuration/ConfigurationSearch.vue'
import SettingsCategory from '@/configuration/SettingsCategory.vue'
import SettingsNavigation from '@/configuration/SettingsNavigation.vue'
import NavigationOrderDialog from '@/configuration/NavigationOrderDialog.vue'
import NavigationResizer from '@/configuration/NavigationResizer.vue'
import SettingsSearchResults from '@/configuration/SettingsSearchResults.vue'
import MaaSection from '@/configuration/sections/MaaSection.vue'
import {
  SETTINGS_PATH,
  TASKS_PATH,
  findSection,
  searchConfiguration,
  settingsGroups,
  settingsSections,
  updateAvailability
} from '@/configuration/catalog'
import { useConfigurationContext } from '@/configuration/context'
import { orderNavigation } from '@/configuration/navigationOrder'
import { useTaskPageScroll } from '@/configuration/taskPageScroll'
import { useConfigStore } from '@/stores/config'
import { useGuiStore } from '@/stores/gui'
import { sessionLocation } from '@/utils/sessionNavigation'
import {
  elementTop,
  highlightReveal,
  setSearchFocus,
  takeSearchFocus,
  watchSettingsAnchor
} from '@/configuration/searchFocus'
import '@/styles/settings.css'

// 设置：Mower 怎样连接与运行，以及它自身的界面、通知、账号与维护。任务在任务配置中。
// 所有分类按右侧导航的顺序上下相连，打开就能看到设置项，可以一直滚动下去；导航的每一行写出
// 这个分类的现状，需要处理的分类标为橙色。地址 /settings/<分类> 跟随当前看到的分类，
// /settings 打开这次会话中上次查看的分类，第一次是连接与启动；#分组 定位到分类中的那一组。
// 内容区较窄时不显示右侧导航，页面顶部改用分类选择。分类的顺序可以自定义，保存在 gui.yml。
defineOptions({ name: 'SettingsPage' })

const route = useRoute()
const router = useRouter()
const config = useConfigStore()
const gui = useGuiStore()
const context = useConfigurationContext()

const orderedGroups = computed(() =>
  orderNavigation(settingsGroups, settingsSections, gui.settingsNavigationOrder)
)
const defaultGroups = orderNavigation(settingsGroups, settingsSections)
const sections = computed(() => orderedGroups.value.flatMap((group) => group.items))
const orderEditing = ref(false)
const orderParts = computed(() => [
  { kind: 'settings', label: '设置', groups: orderedGroups.value, defaultGroups }
])
// 右侧导航的宽度与任务配置共用，拖动它的左边缘调整，保存在 gui.yml。
const navigationWidth = computed(() =>
  gui.configurationNavigationWidth
    ? { '--configuration-nav-width': `${gui.configurationNavigationWidth}px` }
    : undefined
)
const entry = computed(() => findSection(route.params.entry)?.id ?? '')
// 这次会话中上次查看的分类，第一次是排在最前面的分类。
const lastSection = ref(sections.value[0].id)
// 当前看到的分类：导航的高亮和地址都跟随它。
const current = ref(entry.value || lastSection.value)
// 分类中的设置在它接近可见区域时才加载，之后保持挂载，未保存的设备草稿等不会丢失。
const mounted = ref([current.value])

// 开启了 MAA 自动检查更新时，打开设置就加载 MAA 分类，检查不必等到滚到那里。
const autoMaaUpdates = computed(
  () =>
    updateAvailability(context.value, 'MAA').editable &&
    Boolean(
      config.maa_auto_check_update ||
      config.maa_resource_auto_check_update ||
      config.maa_auto_update ||
      config.maa_resource_auto_update
    )
)
const loaded = (id) => mounted.value.includes(id) || (id === 'maa' && autoMaaUpdates.value)

const query = ref('')
const searching = computed(() => Boolean(query.value.trim()))
const results = computed(() => searchConfiguration(query.value, context.value))

const sectionOptions = computed(() =>
  orderedGroups.value.map((group) => ({
    type: 'group',
    key: group.id,
    label: group.title,
    children: group.items.map((section) => ({ label: section.title, value: section.id }))
  }))
)

const isSettingsRoute = () =>
  route.path === SETTINGS_PATH || route.path.startsWith(`${SETTINGS_PATH}/`)

// ---------- 连续页面：每个分类的位置、当前分类和定位 ----------
const scroller = ref(null)
const pages = new Map()
const pageRef = (id) => (element) => {
  const node = element?.$el ?? element
  if (node) pages.set(id, node)
  else pages.delete(id)
}
const pageTop = (id) => pages.get(id)?.offsetTop ?? 0
// 分类标题固定在顶部时占的高度：判断当前分类和定位分组时都从标题下方算起。
const headerHeight = () =>
  pages.get(current.value)?.querySelector?.('.settings-category-header')?.offsetHeight ?? 0

// 平滑地滚到分类开头：每一帧重新读取目标，途中有分类加载、内容变高时仍然停在开头。
const pageScroll = useTaskPageScroll({ scroller })

function mount(id) {
  if (id && !mounted.value.includes(id)) mounted.value.push(id)
}

// 正在滚向的分类：滚动途中导航保持高亮这一项，地址也不随途经的分类变化。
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
  const section = findSection(id)
  if (!section) return
  cancelGroupReveal()
  mount(section.id)
  current.value = section.id
  lastSection.value = section.id
  revealPosition(() => pageTop(section.id), smooth)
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
    const root = pages.get(id)
    if (cancelled || !root) return
    stopWatching = watchSettingsAnchor(root, hash, (target) => {
      const element = scroller.value
      if (!element || searching.value) return
      const { scrollTarget, clear } = highlightReveal(target, focus)
      revealPosition(() => elementTop(element, scrollTarget) - headerHeight() - 16, true)
      clearHighlight = clear
      revealTimer = setTimeout(clear, 2400)
    })
  })
}

function open(id) {
  const section = findSection(id)
  if (!section) return
  query.value = ''
  reveal(section.id)
  if (section.id !== entry.value || route.hash)
    router.push(sessionLocation(router.resolve(section.to), route))
}

// 选择搜索结果：地址改变时由下面的地址监听清空搜索并定位；结果就是当前地址时直接定位。
// 结果是某一项设置时记下它的名称，定位后标出这一行。
function selectResult(result) {
  setSearchFocus(result)
  const target = router.resolve(result.to)
  if (target.path !== route.path || target.hash !== route.hash) return
  query.value = ''
  const id = findSection(target.params.entry)?.id
  if (!id) return
  if (target.hash) revealGroup(id, target.hash)
  else reveal(id)
}

let spyFrame = 0
let addressTimer = 0

watch(searching, (active) => {
  if (active) clearTimeout(addressTimer)
})

function onScroll() {
  if (!spyFrame && globalThis.requestAnimationFrame) spyFrame = requestAnimationFrame(updateCurrent)
}

// 分类标题下方所在的分类就是当前分类；停下片刻后地址换成这个分类，不增加历史记录。
function updateCurrent() {
  spyFrame = 0
  const element = scroller.value
  if (!element || !isSettingsRoute() || revealing || searching.value) return
  const probe = element.scrollTop + headerHeight() + 8
  let id = sections.value[0].id
  for (const section of sections.value) {
    if (pageTop(section.id) <= probe) id = section.id
    else break
  }
  if (id === current.value) return
  current.value = id
  lastSection.value = id
  clearTimeout(addressTimer)
  addressTimer = setTimeout(() => {
    if (isSettingsRoute() && entry.value !== current.value) {
      router.replace(sessionLocation(router.resolve(findSection(current.value).to), route))
    }
  }, 220)
}

// /settings 没有指明分类时换成上次查看的分类的地址。
function settle() {
  if (!isSettingsRoute()) return
  if (!entry.value) {
    router.replace(sessionLocation(router.resolve(findSection(lastSection.value).to), route))
    return
  }
  lastSection.value = entry.value
}

// 地址改变：侧栏快捷入口、导航、搜索结果或连接菜单。滚动更新地址时保留当前位置。
watch(
  () => [route.params, route.hash],
  () => {
    if (!isSettingsRoute()) return
    const wasSearching = searching.value
    query.value = ''
    settle()
    if (!entry.value) return
    if (route.hash) revealGroup(entry.value, route.hash)
    else if (wasSearching || entry.value !== current.value) reveal(entry.value)
  }
)
settle()

let observer
onMounted(() => {
  if (typeof IntersectionObserver !== 'undefined' && scroller.value) {
    observer = new IntersectionObserver(
      (records) => {
        for (const record of records) {
          if (record.isIntersecting) mount(record.target.dataset.settingsSection)
        }
      },
      { root: scroller.value, rootMargin: '100% 0px 100% 0px' }
    )
    for (const element of pages.values()) observer.observe(element)
  }
  if (route.hash && entry.value) revealGroup(entry.value, route.hash)
  else reveal(current.value, { smooth: false })
})

// 离开设置时页面被缓存，滚动区域暂时移出文档，回来时滚动位置会归零。离开前记下当前分类和在
// 这个分类中滚到的位置：回来时地址仍是这个分类就回到原处，地址换成了别的分类就显示那个分类。
let leftAt = null
let returning = false

onBeforeRouteLeave(() => {
  const element = scroller.value
  if (!element || searching.value) {
    leftAt = null
    return
  }
  const offset = revealing ? 0 : element.scrollTop - pageTop(current.value)
  leftAt = { id: current.value, offset }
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
  const id = entry.value || lastSection.value
  if (route.hash && entry.value) revealGroup(id, route.hash)
  else if (id === current.value && leftAt?.id === id)
    revealPosition(() => pageTop(id) + leftAt.offset, false)
  else reveal(id, { smooth: false })
})
onBeforeUnmount(() => {
  observer?.disconnect()
  cancelGroupReveal()
  revealing = null
  pageScroll.dispose()
  clearTimeout(addressTimer)
  if (spyFrame) cancelAnimationFrame(spyFrame)
})
</script>

<template>
  <div class="settings-config settings-page">
    <div class="settings-config-narrow">
      <n-select
        class="settings-config-picker"
        :value="current"
        :options="sectionOptions"
        :consistent-menu-width="false"
        aria-label="选择设置分类"
        @update:value="open"
      />
      <ConfigurationSearch
        v-model="query"
        class="settings-config-search"
        placeholder="搜索设置或任务"
        @keydown.esc="query = ''"
      />
      <SessionLink
        :to="TASKS_PATH"
        class="settings-config-tasks"
        aria-label="任务配置"
        title="任务配置"
      >
        <n-icon :component="CheckboxIcon" aria-hidden="true" />
      </SessionLink>
    </div>
    <div
      ref="scroller"
      class="settings-config-main"
      @scroll.passive="onScroll"
      @pointerdown="pageScroll.interrupt"
      @keydown="pageScroll.interrupt"
    >
      <div class="settings-config-inner">
        <SettingsSearchResults
          v-if="searching"
          :query="query"
          :results="results"
          @select="selectResult"
        />
        <!-- 搜索时保留已加载的分类，其中未保存的设备草稿等不会丢失。 -->
        <div v-show="!searching" class="settings-stream">
          <SettingsCategory
            v-for="section in sections"
            :key="section.id"
            :ref="pageRef(section.id)"
            :section="section"
            :context="context"
            :deferred="!loaded(section.id)"
          >
            <MaaSection v-if="section.id === 'maa'" :eager-updates="autoMaaUpdates" />
          </SettingsCategory>
        </div>
      </div>
    </div>

    <aside class="settings-config-aside" :style="navigationWidth">
      <NavigationResizer />
      <div class="settings-config-aside-head">
        <ConfigurationSearch
          v-model="query"
          class="settings-config-aside-search"
          placeholder="搜索设置或任务"
          @keydown.esc="query = ''"
        />
        <button
          type="button"
          class="settings-config-tasks settings-config-order"
          aria-label="调整设置分类顺序"
          title="调整设置分类顺序"
          @click="orderEditing = true"
        >
          <n-icon :component="SwapVerticalOutline" aria-hidden="true" />
        </button>
        <SessionLink
          :to="TASKS_PATH"
          class="settings-config-tasks"
          aria-label="任务配置"
          title="任务配置"
        >
          <n-icon :component="CheckboxIcon" aria-hidden="true" />
        </SessionLink>
      </div>
      <SettingsNavigation :context="context" :active="current" @select="reveal" />
    </aside>
    <NavigationOrderDialog
      v-model:show="orderEditing"
      title="调整设置分类顺序"
      :parts="orderParts"
    />
  </div>
</template>

<style scoped>
/* 页面正好占满内容区，整页不滚动：左侧连续的设置单独滚动，右侧分类导航贴着窗口右边、占满高度。
   与任务配置的布局相同。 */
.settings-config {
  --settings-page-inline: 32px;
  display: grid;
  grid-template: auto minmax(0, 1fr) / minmax(0, 1fr) auto;
  flex: 1 1 0;
  align-self: stretch;
  width: 100%;
  min-height: 0;
}

/* 始终为滚动条留出位置：内容变高或变矮时滚动条出现、消失，页面宽度不跟着跳动。 */
.settings-config-main {
  grid-area: 2 / 1;
  min-width: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
  scrollbar-gutter: stable;
  container: settings-pages / size;
}

.settings-config-inner {
  position: relative;
  box-sizing: border-box;
  max-width: calc(900px + 2 * var(--settings-page-inline));
  margin: 0 auto;
  padding: 0 var(--settings-page-inline);
  container: settings-content / inline-size;
}

/* 分类之间以细线分隔；最后一个分类至少占满一屏，导航点到它时也能滚到它的开头。 */
.settings-stream > .settings-category {
  padding-bottom: 48px;
}

.settings-stream > .settings-category + .settings-category {
  border-top: 1px solid var(--settings-border);
}

.settings-stream > .settings-category:last-child {
  box-sizing: border-box;
  min-height: 100cqh;
}

.settings-config-aside {
  position: relative;
  grid-area: 1 / 2 / 3;
  display: flex;
  flex-direction: column;
  width: min(var(--configuration-nav-width, 264px), 45cqw);
  min-width: 0;
  min-height: 0;
  border-left: 1px solid var(--settings-border);
}

/* 导航顶部：搜索和任务配置入口。 */
.settings-config-aside-head {
  display: flex;
  align-items: center;
  gap: 4px;
  padding: 14px 12px 4px 16px;
}

.settings-config-aside-search {
  flex: 1 1 auto;
  min-width: 0;
}

.settings-config-aside-head :deep(.configuration-search),
.settings-config-narrow :deep(.configuration-search) {
  margin-bottom: 0;
}

.settings-config-tasks {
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

.settings-config-tasks:hover,
.settings-config-tasks:focus-visible {
  background: var(--mower-control-hover);
}

.settings-config-order {
  padding: 0;
  border: 0;
  background: transparent;
  cursor: pointer;
}

/* 较窄时才出现的顶部工具条。 */
.settings-config-narrow {
  grid-area: 1 / 1;
  display: none;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  padding: 10px var(--settings-page-inline);
}

.settings-config-picker {
  flex: 0 1 180px;
}

.settings-config-search {
  flex: 1 1 160px;
  min-width: 0;
}

/* 常见的笔记本窗口中收窄右侧导航；更窄时放不下，改用顶部的分类选择。 */
@container main-content (max-width: 1000px) {
  .settings-config {
    --settings-page-inline: 20px;
  }

  .settings-config-aside {
    --settings-nav-font-size: 13px;
    width: min(var(--configuration-nav-width, 236px), 45cqw);
  }
}

@container main-content (max-width: 760px) {
  .settings-config-aside {
    display: none;
  }

  .settings-config-narrow {
    display: flex;
  }
}

@container main-content (max-width: 720px) {
  .settings-config {
    --settings-page-inline: 14px;
  }
}
</style>
