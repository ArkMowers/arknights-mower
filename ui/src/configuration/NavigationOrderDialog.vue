<script setup>
import { computed, ref, watch } from 'vue'
import draggable from 'vuedraggable'
import ReorderThreeOutline from '@vicons/ionicons5/es/ReorderThreeOutline'
import { useGuiStore } from '@/stores/gui'
import { normalizeSortablePreview } from '@/utils/sortablePreview'
import { configurationIcons } from './icons'
import { navigationOrderOf, sameNavigationOrder } from './navigationOrder'
import '@/styles/drag.css'

// 调整右侧导航的顺序：拖动分组标题前的把手调整分组，拖动条目在它的分组内调整。
// 保存后写入 gui.yml，导航和页面内容一起换成新顺序；恢复默认只改变窗口中的排列，保存后才生效。
// 任务配置与设置合为一页时，任务和设置两部分在同一个窗口中分别调整，各自保存。
const props = defineProps({
  show: Boolean,
  title: { type: String, required: true },
  // 每一部分：kind（tasks 或 settings）、label（两部分时的小标题）、groups 和 defaultGroups。
  parts: { type: Array, required: true }
})
const emit = defineEmits(['update:show'])
const gui = useGuiStore()
const drafts = ref([])

const copy = (groups) => groups.map((group) => ({ ...group, items: [...group.items] }))

watch(
  () => props.show,
  (show) => {
    if (!show) return
    drafts.value = props.parts.map((part) => ({ ...part, draft: copy(part.groups) }))
    gui.navigationOrderError = ''
    void gui.load()
  },
  { immediate: true }
)

const changedParts = computed(() =>
  drafts.value.filter((part) => !sameNavigationOrder(part.draft, part.groups))
)
const isDefault = computed(() =>
  drafts.value.every((part) => sameNavigationOrder(part.draft, part.defaultGroups))
)

const dragOptions = {
  animation:
    typeof window !== 'undefined' && window.matchMedia?.('(prefers-reduced-motion: reduce)').matches
      ? 0
      : 150,
  forceFallback: true,
  fallbackOnBody: true,
  fallbackTolerance: 8,
  delay: 180,
  delayOnTouchOnly: true,
  touchStartThreshold: 6,
  ghostClass: 'mower-drag-ghost',
  chosenClass: 'mower-drag-chosen',
  fallbackClass: 'mower-drag-fallback'
}

function close() {
  if (!gui.navigationOrderSaving) emit('update:show', false)
}

function restoreDefault() {
  for (const part of drafts.value) part.draft = copy(part.defaultGroups)
}

async function save() {
  for (const part of changedParts.value) {
    if (!(await gui.setNavigationOrder(part.kind, navigationOrderOf(part.draft)))) return
  }
  close()
}
</script>

<template>
  <n-modal
    :show="show"
    preset="card"
    :title="title"
    :style="{ width: 'min(420px, calc(100vw - 32px))' }"
    :mask-closable="!gui.navigationOrderSaving"
    :closable="!gui.navigationOrderSaving"
    @update:show="(value) => !value && close()"
  >
    <p class="nav-order-hint">拖动分组名称前的把手调整分组顺序，拖动条目在分组内调整顺序。</p>
    <div class="nav-order-parts">
      <section v-for="part in drafts" :key="part.kind" class="nav-order-part">
        <h3 v-if="drafts.length > 1" class="nav-order-part-title">{{ part.label }}</h3>
        <draggable
          v-model="part.draft"
          item-key="id"
          handle=".nav-order-group-handle"
          class="nav-order-groups"
          v-bind="dragOptions"
          @start="normalizeSortablePreview"
        >
          <template #item="{ element: group }">
            <section class="nav-order-group" :data-order-group="group.id">
              <h3 class="nav-order-heading">
                <n-icon
                  class="nav-order-group-handle"
                  :component="ReorderThreeOutline"
                  :aria-label="`拖动调整${group.title}的位置`"
                />
                {{ group.title }}
              </h3>
              <draggable
                v-model="group.items"
                item-key="id"
                class="nav-order-items"
                :group="{ name: `nav-order-${group.id}`, pull: false, put: false }"
                v-bind="dragOptions"
                @start="normalizeSortablePreview"
              >
                <template #item="{ element: item }">
                  <div class="nav-order-item" :data-order-item="item.id">
                    <n-icon
                      class="nav-order-icon"
                      :component="configurationIcons[item.id]"
                      aria-hidden="true"
                    />
                    <span class="nav-order-name">{{ item.title }}</span>
                    <n-icon
                      class="nav-order-grip"
                      :component="ReorderThreeOutline"
                      aria-hidden="true"
                    />
                  </div>
                </template>
              </draggable>
            </section>
          </template>
        </draggable>
      </section>
    </div>
    <p v-if="gui.navigationOrderError" class="nav-order-error" role="alert">
      {{ gui.navigationOrderError }}
    </p>
    <template #footer>
      <div class="nav-order-actions">
        <n-button text :disabled="isDefault || gui.navigationOrderSaving" @click="restoreDefault">
          恢复默认
        </n-button>
        <span class="nav-order-spacer" />
        <n-button :disabled="gui.navigationOrderSaving" @click="close">取消</n-button>
        <n-button
          type="primary"
          :loading="gui.navigationOrderSaving"
          :disabled="!gui.loaded"
          @click="save"
        >
          保存
        </n-button>
      </div>
    </template>
  </n-modal>
</template>

<style scoped>
.nav-order-hint {
  margin: 0 0 12px;
  color: var(--mower-text-muted);
  font-size: 12.5px;
}

.nav-order-parts {
  display: grid;
  gap: 18px;
  max-height: min(60vh, 560px);
  overflow-y: auto;
}

.nav-order-part-title {
  margin: 0 0 8px;
  font-size: 14px;
  font-weight: 600;
  line-height: 22px;
}

.nav-order-groups {
  display: grid;
  gap: 14px;
}

.nav-order-heading {
  display: flex;
  align-items: center;
  gap: 6px;
  margin: 0 0 6px;
  color: var(--mower-text-muted);
  font-size: 12.5px;
  font-weight: 600;
  line-height: 20px;
}

.nav-order-group-handle {
  color: var(--mower-text-muted);
  font-size: 16px;
  cursor: grab;
}

.nav-order-items {
  display: grid;
  gap: 4px;
}

/* 每个条目是一行：图标、名称，右端是可以拖动的提示。 */
.nav-order-item {
  display: flex;
  align-items: center;
  gap: 8px;
  min-height: 36px;
  padding: 0 10px;
  border: 1px solid var(--mower-border);
  border-radius: calc(8px * var(--mower-corner-scale));
  corner-shape: var(--mower-corner-shape);
  background: var(--mower-surface);
  cursor: grab;
  user-select: none;
}

.nav-order-icon {
  flex: none;
  font-size: 16px;
}

.nav-order-name {
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.nav-order-grip {
  flex: none;
  color: var(--mower-text-muted);
}

.nav-order-error {
  margin: 12px 0 0;
  color: var(--mower-error);
  font-size: 12.5px;
}

.nav-order-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

.nav-order-spacer {
  flex: 1 1 auto;
}
</style>
