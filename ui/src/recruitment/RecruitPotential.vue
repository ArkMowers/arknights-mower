<script setup>
import { computed } from 'vue'
import one from '../assets/recruitment/potential-0.png'
import two from '../assets/recruitment/potential-1.png'
import three from '../assets/recruitment/potential-2.png'
import four from '../assets/recruitment/potential-3.png'
import five from '../assets/recruitment/potential-4.png'
import six from '../assets/recruitment/potential-5.png'

// PRTS 的潜能图片按 0 到 5 编号，公招数据按 1 到 6 记录。
const images = [one, two, three, four, five, six]
const props = defineProps({ level: Number, unowned: Boolean })
const icon = computed(() => (Number.isInteger(props.level) ? images[props.level - 1] : null))
const label = computed(() => (props.level === 6 ? '满潜' : props.level + '潜'))
</script>

<template>
  <span v-if="unowned" class="rc-new" data-tip="未持有" aria-label="未持有">NEW</span>
  <img
    v-else-if="icon"
    class="potential"
    :src="icon"
    :data-tip="label"
    :alt="label"
    draggable="false"
  />
</template>

<style scoped>
.potential {
  flex: none;
  display: block;
  width: var(--potential-size, 26px);
  height: var(--potential-size, 26px);
  object-fit: contain;
  background: radial-gradient(
    closest-side,
    rgb(18 35 48 / 46%),
    rgb(18 35 48 / 23%) 56%,
    transparent 100%
  );
  filter: drop-shadow(0 0 0.9px rgb(11 26 43 / 85%)) drop-shadow(0 1px 2px rgb(12 27 39 / 38%));
  user-select: none;
}
</style>
