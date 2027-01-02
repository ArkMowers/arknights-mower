<script setup>
import { onBeforeUnmount, onDeactivated, ref } from 'vue'
import { useGuiStore } from '@/stores/gui'

// 右侧导航左边缘的分隔条：左右拖动调整导航宽度，双击恢复默认宽度；聚焦后也可以用左右方向键调整。
// 宽度保存在 gui.yml，任务配置和设置共用；导航最宽占内容区的 45%。
const MIN_WIDTH = 200
const MAX_WIDTH = 480
const KEY_STEP = 16

const gui = useGuiStore()
const root = ref(null)
const dragging = ref(false)
let stopDrag = null

const aside = () => root.value?.parentElement

function clampWidth(width) {
  const page = aside()?.parentElement
  const limit = page?.clientWidth ? Math.round(page.clientWidth * 0.45) : MAX_WIDTH
  return Math.max(MIN_WIDTH, Math.min(MAX_WIDTH, limit, Math.round(width)))
}

function startDrag(event) {
  const element = aside()
  if (event.button !== 0 || !element) return
  event.preventDefault()
  stopDrag?.(false)
  const previous = gui.configurationNavigationWidth
  const startX = event.clientX
  const startWidth = element.offsetWidth
  // 界面缩放时屏幕上的距离与 CSS 像素不同，按导航现在的显示宽度换算。
  const scale = startWidth ? element.getBoundingClientRect().width / startWidth : 1
  let width = startWidth
  const documentRoot = element.ownerDocument.documentElement
  const move = (moveEvent) => {
    if (moveEvent.pointerId !== event.pointerId) return
    width = clampWidth(startWidth + (startX - moveEvent.clientX) / (scale || 1))
    gui.previewConfigurationNavigationWidth(width)
  }
  const finish = (save) => {
    element.ownerDocument.removeEventListener('pointermove', move)
    element.ownerDocument.removeEventListener('pointerup', up)
    element.ownerDocument.removeEventListener('pointercancel', cancel)
    documentRoot.classList.remove('configuration-nav-resizing')
    dragging.value = false
    stopDrag = null
    if (save && width !== startWidth) void gui.setConfigurationNavigationWidth(width)
    else gui.previewConfigurationNavigationWidth(previous)
  }
  const up = (upEvent) => {
    if (upEvent.pointerId === event.pointerId) finish(true)
  }
  const cancel = (cancelEvent) => {
    if (cancelEvent.pointerId === event.pointerId) finish(false)
  }
  element.ownerDocument.addEventListener('pointermove', move)
  element.ownerDocument.addEventListener('pointerup', up)
  element.ownerDocument.addEventListener('pointercancel', cancel)
  documentRoot.classList.add('configuration-nav-resizing')
  dragging.value = true
  stopDrag = finish
}

function onKeydown(event) {
  if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return
  event.preventDefault()
  const current = aside()?.offsetWidth ?? gui.configurationNavigationWidth ?? MIN_WIDTH
  void gui.setConfigurationNavigationWidth(
    clampWidth(current + (event.key === 'ArrowLeft' ? KEY_STEP : -KEY_STEP))
  )
}

function resetWidth() {
  void gui.setConfigurationNavigationWidth(null)
}

onBeforeUnmount(() => stopDrag?.(false))
onDeactivated(() => stopDrag?.(false))
</script>

<template>
  <div
    ref="root"
    class="configuration-nav-resizer"
    :class="{ 'configuration-nav-resizer--dragging': dragging }"
    role="separator"
    aria-orientation="vertical"
    aria-label="调整导航宽度"
    data-tip="拖动调整导航宽度，双击恢复默认宽度"
    tabindex="0"
    :aria-valuemin="MIN_WIDTH"
    :aria-valuemax="MAX_WIDTH"
    :aria-valuenow="gui.configurationNavigationWidth ?? undefined"
    @pointerdown="startDrag"
    @dblclick="resetWidth"
    @keydown="onKeydown"
  />
</template>

<style>
/* 分隔条压在导航的左边线上，指针停留、聚焦或拖动时边线变成主题色。 */
.configuration-nav-resizer {
  position: absolute;
  top: 0;
  bottom: 0;
  left: -4px;
  z-index: 6;
  width: 8px;
  cursor: col-resize;
  touch-action: none;
}

.configuration-nav-resizer::after {
  position: absolute;
  top: 0;
  bottom: 0;
  left: 3px;
  width: 2px;
  background: transparent;
  content: '';
  transition: background-color 120ms ease;
}

.configuration-nav-resizer:focus-visible {
  outline: none;
}

.configuration-nav-resizer:hover::after,
.configuration-nav-resizer:focus-visible::after,
.configuration-nav-resizer--dragging::after {
  background: color-mix(in srgb, var(--mower-primary) 55%, transparent);
}

/* 拖动期间整个页面保持左右调整的指针，也不会选中文字。 */
.configuration-nav-resizing,
.configuration-nav-resizing * {
  cursor: col-resize !important;
  user-select: none !important;
}
</style>
