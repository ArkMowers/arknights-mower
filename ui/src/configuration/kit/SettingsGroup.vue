<script setup>
import { useId } from 'vue'
import '@/styles/settings.css'

// 设置分组：标题在外，内容在一块带边框的表面上，行与行之间以细线分隔。
// anchor 是页面内的定位点：搜索结果和其他页面的链接用它直接到达这一组。
// plain 用于自带外框的内容（例如仍使用 n-card 的更新面板），不再套一层表面。
defineProps({
  anchor: { type: String, default: undefined },
  title: { type: String, default: '' },
  description: { type: String, default: '' },
  plain: Boolean
})
const headingId = useId()
</script>

<template>
  <section
    :id="anchor"
    class="settings-group"
    :aria-labelledby="title || $slots.title ? headingId : undefined"
  >
    <header v-if="title || $slots.title || $slots.actions" class="settings-group-header">
      <div class="settings-group-heading">
        <h3 :id="headingId" class="settings-group-title">
          <slot name="title">{{ title }}</slot>
        </h3>
        <p v-if="description || $slots.description" class="settings-group-description">
          <slot name="description">{{ description }}</slot>
        </p>
      </div>
      <div v-if="$slots.actions" class="settings-group-actions"><slot name="actions" /></div>
    </header>
    <div :class="plain ? 'settings-group-plain' : 'settings-group-surface'"><slot /></div>
    <div v-if="$slots.footer" class="settings-group-footer"><slot name="footer" /></div>
  </section>
</template>
