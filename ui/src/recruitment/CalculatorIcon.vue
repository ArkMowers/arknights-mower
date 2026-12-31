<script setup>
defineProps({ name: { type: String, required: true } })
const paths = {
  sort: 'M3 5h11M3 10h8M3 15h5M17 5v14m-4-4 4 4 4-4',
  ascending: 'M3 5h11M3 10h8M3 15h5M17 19V5m-4 4 4-4 4 4',
  down: 'm6 9 6 6 6-6',
  check: 'm4 12 5 5 11-11',
  close: 'm6 6 12 12M18 6 6 18',
  swap: 'M4 8h15l-4-4M20 16H5l4 4',
  undo: 'M4 11h10a6 6 0 0 1 6 6M10 5l-6 6 6 6'
}
</script>
<template>
  <svg
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    stroke-width="1.9"
    stroke-linecap="round"
    stroke-linejoin="round"
    aria-hidden="true"
  >
    <path :d="paths[name]" />
  </svg>
</template>
