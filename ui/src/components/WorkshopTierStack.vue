<script setup>
import { computed, onBeforeUnmount, ref } from 'vue'
import { NPopover } from 'naive-ui'
import '@/styles/logGlassSurface.css'

// 材料档位（T5 至 T2）：写档位名称，叠放前几种材料的图标，其余写成“+N”。指针停留、键盘聚焦
// 或点击时显示这一档的全部材料，与运行日志中人数较多的干员组用同一种做法；点击后固定显示，
// 再次点击、按 Esc 或点击别处时收起。
const props = defineProps({
  label: { type: String, required: true },
  materials: { type: Array, default: () => [] },
  max: { type: Number, default: 4 }
})

const shown = computed(() => props.materials.slice(0, props.max))
const rest = computed(() => Math.max(0, props.materials.length - shown.value.length))
const summary = computed(() =>
  props.materials.length
    ? `${props.label}：${props.materials.map((item) => item.name).join('、')}，共 ${props.materials.length} 种`
    : `${props.label}，当前资源中没有这一档的配方`
)

const open = ref(false)
const pinned = ref(false)
let closeTimer = null

function cancelClose() {
  clearTimeout(closeTimer)
  closeTimer = null
}

function show() {
  cancelClose()
  open.value = true
}

function close() {
  cancelClose()
  open.value = false
  pinned.value = false
}

function scheduleClose() {
  cancelClose()
  if (!pinned.value) closeTimer = setTimeout(close, 120)
}

function toggle() {
  if (open.value && pinned.value) close()
  else {
    show()
    pinned.value = true
  }
}

const hideBrokenIcon = (event) => {
  event.target.style.visibility = 'hidden'
}

onBeforeUnmount(cancelClose)
</script>

<template>
  <NPopover
    :show="open"
    trigger="manual"
    placement="bottom-start"
    :show-arrow="false"
    :space="4"
    class="mower-log-glass-surface workshop-tier-surface"
    :theme-overrides="{ color: 'transparent', borderRadius: '12px', boxShadow: 'none' }"
    @clickoutside="close"
    @mouseenter="cancelClose"
    @mouseleave="scheduleClose"
  >
    <template #trigger>
      <button
        type="button"
        class="workshop-tier"
        :aria-label="summary"
        aria-haspopup="dialog"
        :aria-expanded="open"
        @mouseenter="show"
        @mouseleave="scheduleClose"
        @focus="show"
        @blur="scheduleClose"
        @click="toggle"
        @keydown.esc.stop="close"
      >
        <span class="workshop-tier-label">{{ label }}</span>
        <span v-if="shown.length" class="workshop-tier-icons" aria-hidden="true">
          <img
            v-for="item in shown"
            :key="item.name"
            :src="item.icon"
            alt=""
            loading="lazy"
            draggable="false"
            @error="hideBrokenIcon"
          />
        </span>
        <span v-if="rest" class="workshop-tier-rest" aria-hidden="true">+{{ rest }}</span>
      </button>
    </template>
    <div class="workshop-tier-panel" role="dialog" :aria-label="`${label}的全部材料`">
      <div class="workshop-tier-title">
        {{ label }}<span v-if="materials.length"> · {{ materials.length }} 种</span>
      </div>
      <ul v-if="materials.length" class="workshop-tier-list">
        <li v-for="item in materials" :key="item.name">
          <img :src="item.icon" alt="" loading="lazy" @error="hideBrokenIcon" />
          {{ item.name }}
        </li>
      </ul>
      <p class="workshop-tier-note">
        {{
          materials.length ? '资源更新新增的同档配方会自动纳入。' : '当前资源中没有这一档的配方。'
        }}
      </p>
    </div>
  </NPopover>
</template>

<style scoped>
/* 与配方表中的文字同高的小块：档位名称、叠放的图标和其余数量。 */
.workshop-tier {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 26px;
  padding: 0 10px 0 9px;
  border: 1px solid var(--settings-border, var(--mower-border));
  border-radius: 999px;
  background: var(--mower-surface);
  color: var(--mower-text);
  font: inherit;
  font-size: 12.5px;
  font-weight: 550;
  cursor: pointer;
  transition: border-color 0.12s ease;
}

.workshop-tier:hover,
.workshop-tier[aria-expanded='true'] {
  border-color: color-mix(in srgb, var(--mower-primary) 55%, transparent);
}

.workshop-tier:focus-visible {
  outline: 2px solid var(--mower-primary);
  outline-offset: 2px;
}

.workshop-tier-icons {
  display: inline-flex;
  align-items: center;
}

/* 图标叠放：每个图标一圈底色，与旁边的图标分开。 */
.workshop-tier-icons img {
  width: 20px;
  height: 20px;
  border-radius: 50%;
  background: var(--mower-surface);
  box-shadow: 0 0 0 1.5px var(--mower-surface);
  object-fit: contain;
}

.workshop-tier-icons img + img {
  margin-left: -6px;
}

.workshop-tier-rest {
  color: var(--mower-text-muted);
  font-size: 11.5px;
  font-weight: 400;
  font-variant-numeric: tabular-nums;
}

.workshop-tier-panel {
  display: grid;
  gap: 8px;
  width: min(340px, calc(100vw - 56px));
  font-size: 12.5px;
}

.workshop-tier-title {
  font-weight: 600;
}

.workshop-tier-title span {
  color: var(--mower-text-muted);
  font-size: 12px;
  font-weight: 400;
}

.workshop-tier-list {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(140px, 1fr));
  gap: 6px 12px;
  max-height: 260px;
  margin: 0;
  padding: 0;
  overflow: auto;
  list-style: none;
}

.workshop-tier-list li {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

.workshop-tier-list img {
  flex: none;
  width: 22px;
  height: 22px;
  object-fit: contain;
}

.workshop-tier-note {
  margin: 0;
  color: var(--mower-text-muted);
  font-size: 12px;
}

@media (prefers-reduced-motion: reduce) {
  .workshop-tier {
    transition: none;
  }
}
</style>
