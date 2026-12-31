<script setup>
import { ref } from 'vue'
import RecruitPotential from './RecruitPotential.vue'
defineProps({ op: { type: Object, required: true } })
const broken = ref(false)
</script>
<template>
  <span class="pic">
    <img
      v-if="!broken"
      :src="op.avatar"
      class="portrait"
      draggable="false"
      loading="lazy"
      alt=""
      @error="broken = true"
    />
    <span v-else class="portrait fallback">{{ op.name[0] }}</span>
    <RecruitPotential v-if="op.unowned" unowned class="badge" />
    <span
      v-else-if="op.potential"
      class="rank"
      :data-rank="op.fullPotential ? '满潜' : '潜能 ' + op.potential"
    >
      <RecruitPotential class="pot" :level="op.potential" />
    </span>
  </span>
  <span class="opName" :class="{ long: op.name.length > 4 }">{{ op.name }}</span>
</template>
