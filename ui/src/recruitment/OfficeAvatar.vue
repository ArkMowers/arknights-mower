<script setup>
import { ref } from 'vue'
defineProps({ person: { type: Object, required: true } })
const failed = ref('')
</script>
<template>
  <img
    v-if="person.avatar && failed !== person.avatar"
    :src="person.avatar"
    :alt="person.name"
    draggable="false"
    @error="failed = person.avatar"
  />
  <span v-else class="avatar-initial" :aria-label="person.name">{{ person.name[0] }}</span>
</template>
