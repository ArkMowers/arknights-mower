<script setup>
import one from '../assets/recruitment/rarity-1.png'
import three from '../assets/recruitment/rarity-3.png'
import four from '../assets/recruitment/rarity-4.png'
import five from '../assets/recruitment/rarity-5.png'
import six from '../assets/recruitment/rarity-6.png'

defineProps({ stars: { type: Number, required: true } })
const ranks = [null, one, one, three, four, five, six]
</script>
<template>
  <span v-if="ranks[stars]" class="recruit-stars" role="img" :aria-label="stars + '星'">
    <img :src="ranks[stars]" alt="" draggable="false" />
    <img v-if="stars === 2" :src="one" alt="" draggable="false" />
  </span>
</template>
<style scoped>
.recruit-stars {
  display: inline-flex;
  align-items: center;
  vertical-align: middle;
  height: var(--star-size, 20px);
  max-width: 100%;
}
img {
  height: 100%;
  max-width: 100%;
  object-fit: contain;
  filter: drop-shadow(0 1px 1px rgb(65 40 8 / 12%));
}
img + img {
  margin-left: calc(var(--star-size, 20px) * -0.4);
}
</style>
