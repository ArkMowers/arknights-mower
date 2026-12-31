<script setup>
import { inject, ref, watch } from 'vue'
import { NDrawer, NDrawerContent } from 'naive-ui'

const props = defineProps({
  show: Boolean,
  title: { type: String, required: true },
  width: { type: Number, default: 560 }
})
defineEmits(['close'])
const mobile = inject('mobile', ref(false))
let trigger
watch(
  () => props.show,
  (open) => {
    if (open) trigger = document.activeElement
  }
)
function restoreFocus() {
  if (!props.show && trigger?.isConnected) trigger.focus({ preventScroll: true })
}
</script>

<template>
  <n-drawer
    :show="show"
    :placement="mobile ? 'bottom' : 'right'"
    :width="mobile ? undefined : 'min(' + width + 'px, 95vw)'"
    :height="mobile ? '85dvh' : undefined"
    class="recruit-drawer"
    @update:show="!$event && $emit('close')"
    @after-leave="restoreFocus"
  >
    <n-drawer-content :title="title" closable>
      <div class="rc-drawer">
        <slot />
      </div>
    </n-drawer-content>
  </n-drawer>
</template>
