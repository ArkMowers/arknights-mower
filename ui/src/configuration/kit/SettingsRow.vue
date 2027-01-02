<script setup>
import { computed, useId, useSlots } from 'vue'

// 设置行：左侧说明这一项做什么，右侧是控件。stacked 用于地址、列表等较宽的输入，
// 控件放到说明下方。分组较窄时，开关和短选项仍与标签同行，说明放在下一行。
// 默认插槽提供说明的 id，控件可以用 aria-describedby 关联这段说明。
const props = defineProps({
  label: { type: String, default: '' },
  description: { type: String, default: '' },
  stacked: Boolean,
  disabled: Boolean,
  anchor: { type: String, default: undefined }
})
const slots = useSlots()
const descriptionId = useId()
const described = computed(() => Boolean(props.description || slots.description))
</script>

<template>
  <div
    :id="anchor"
    class="settings-row"
    :class="{ 'settings-row--stacked': stacked, 'settings-row--disabled': disabled }"
  >
    <div class="settings-row-text">
      <div class="settings-row-label">
        <slot name="label">{{ label }}</slot>
      </div>
      <div v-if="described" :id="descriptionId" class="settings-row-description">
        <slot name="description">{{ description }}</slot>
      </div>
    </div>
    <div v-if="$slots.default" class="settings-row-control">
      <slot :description-id="described ? descriptionId : undefined" />
    </div>
    <div v-if="$slots.extra" class="settings-row-extra"><slot name="extra" /></div>
  </div>
</template>
