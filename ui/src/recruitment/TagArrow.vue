<script setup>
defineProps({ angle: { type: Number, default: 0 } })
</script>
<template>
  <svg
    width="16"
    height="16"
    viewBox="0 0 16 16"
    aria-hidden="true"
    :style="{ transform: 'rotate(' + angle + 'deg)' }"
  >
    <path
      d="m3.6 6 4.4 4.5L12.4 6"
      fill="none"
      stroke="currentColor"
      stroke-width="1.6"
      stroke-linecap="round"
      stroke-linejoin="round"
    />
  </svg>
</template>
