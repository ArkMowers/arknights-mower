<script setup>
import moodIcon from '../assets/recruitment/mood.png'
import OfficeAvatar from './OfficeAvatar.vue'
defineProps({ metric: { type: Object, required: true } })
</script>
<template>
  <span class="oi-caption">{{ metric.label }}</span>
  <span class="oi-stack">
    <OfficeAvatar
      v-for="person in metric.people.slice(0, 5)"
      :key="person.name"
      :person="person"
      :class="{ 'is-inactive': person.active === false }"
    />
  </span>
  <span class="oi-value"
    ><img v-if="metric.mood" :src="moodIcon" alt="心情" class="mood-icon" />
    <strong>{{ metric.value }}</strong><small v-if="metric.unit">{{ metric.unit }}</small>
  </span>
</template>
