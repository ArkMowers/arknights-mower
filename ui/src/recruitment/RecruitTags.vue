<script setup>
import { rareTagStyle } from './format'
import { isRareTag } from './tags'

defineProps({
  tags: { type: Array, required: true },
  selected: Array
})
</script>

<template>
  <span class="rc-chips">
    <span
      v-for="tag in tags"
      :key="tag"
      class="rc-chip"
      :class="{ 'is-on': selected?.includes(tag), 'is-rare': isRareTag(tag) }"
      :style="rareTagStyle(tag)"
    >
      <span v-if="selected?.includes(tag)" class="rc-sr">已选</span>{{ tag }}
    </span>
  </span>
</template>
