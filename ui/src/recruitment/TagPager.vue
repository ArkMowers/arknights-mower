<script setup>
import { computed } from 'vue'
const props = defineProps({ page: Number, count: Number, size: Number })
defineEmits(['turn'])
const pages = computed(() => Math.ceil(props.count / props.size))
</script>
<template>
  <div
    v-if="pages > 1"
    class="pager"
    role="group"
    :aria-label="size === 2 ? '记录翻页' : '排行翻页'"
  >
    <button type="button" :disabled="page <= 0" @click="$emit('turn', -1)">上一页</button>
    <span>{{ page + 1 }} / {{ pages }}</span>
    <button type="button" :disabled="page >= pages - 1" @click="$emit('turn', 1)">下一页</button>
  </div>
</template>
