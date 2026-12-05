<script setup>
import { nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import { createHoverTips, placeTip } from '@/utils/hoverTips'

// 应用自己的悬停提示，代替带 title 元素的原生提示（规则见 utils/hoverTips.js）。
// 放在 n-config-provider 里面，颜色和圆角随主题与圆角设置变化，与 Naive UI 的提示一致。
// 元素或它的外层写 data-tip-placement（top、right、left）时，提示改到那一侧。
const tip = ref(null)
const text = ref('')
const keys = ref([])
const shown = ref(false)
const position = ref({ x: 0, y: 0, placement: 'bottom' })
let controller
let anchor = null

// 界面缩放写在根元素的 zoom 上：位置按屏幕上的坐标计算，再换算成缩放前的长度。
function place() {
  const element = tip.value
  if (!anchor || !element) return
  const zoom = Number.parseFloat(getComputedStyle(document.documentElement).zoom) || 1
  const box = element.getBoundingClientRect()
  const side = anchor.closest('[data-tip-placement]')?.dataset.tipPlacement || 'bottom'
  const { x, y, placement } = placeTip(
    anchor.getBoundingClientRect(),
    { width: box.width, height: box.height },
    { width: window.innerWidth, height: window.innerHeight },
    { side }
  )
  position.value = { x: x / zoom, y: y / zoom, placement }
}

function show(element, value, shortcuts) {
  anchor = element
  text.value = value
  keys.value = shortcuts
  shown.value = true
  nextTick(place)
}

function hide() {
  anchor = null
  shown.value = false
}

onMounted(() => {
  controller = createHoverTips({ show, hide })
})
onBeforeUnmount(() => controller?.destroy())
</script>

<template>
  <div
    ref="tip"
    class="mower-tip"
    :class="{ 'mower-tip--shown': shown }"
    :data-placement="position.placement"
    role="tooltip"
    :aria-hidden="shown ? undefined : 'true'"
    :style="{ transform: `translate(${position.x}px, ${position.y}px)` }"
  >
    <span class="mower-tip-text">{{ text }}</span>
    <kbd v-for="key in keys" :key="key" class="mower-tip-key">{{ key }}</kbd>
  </div>
</template>

<style scoped>
/* 浅色主题下是黑底提示；深色主题下是比页面更浅的深灰，带一圈浅色细边。快捷键写成一枚浅色小标签。 */
.mower-tip {
  position: fixed;
  top: 0;
  left: 0;
  z-index: 7000;
  display: flex;
  align-items: center;
  gap: 8px;
  box-sizing: border-box;
  max-width: 280px;
  padding: 5px 9px;
  border-radius: calc(8px * var(--mower-corner-scale));
  corner-shape: var(--mower-corner-shape);
  background: var(--mower-tooltip);
  box-shadow: var(--mower-tooltip-shadow);
  color: var(--mower-tooltip-text);
  font-size: 12.5px;
  line-height: 18px;
  white-space: pre-line;
  overflow-wrap: anywhere;
  pointer-events: none;
  visibility: hidden;
  opacity: 0;
  transition:
    opacity 0.1s ease,
    visibility 0.1s;
}

.mower-tip--shown {
  visibility: visible;
  opacity: 1;
}

.mower-tip-text {
  min-width: 0;
}

.mower-tip-key {
  flex: none;
  padding: 0 6px;
  border-radius: calc(5px * var(--mower-corner-scale));
  corner-shape: var(--mower-corner-shape);
  background: color-mix(in srgb, var(--mower-tooltip-text) 16%, transparent);
  color: color-mix(in srgb, var(--mower-tooltip-text) 78%, transparent);
  font: inherit;
  font-size: 11.5px;
  white-space: nowrap;
}

@media (prefers-reduced-motion: reduce) {
  .mower-tip {
    transition: none;
  }
}
</style>
