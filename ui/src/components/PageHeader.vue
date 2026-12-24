<template>
  <div class="page-header">
    <div class="page-header__heading">
      <h1 class="page-header__title">
        <slot />
      </h1>
      <div v-if="$slots.context" class="page-header__context">
        <slot name="context" />
      </div>
    </div>
    <div v-if="$slots.actions" class="page-header__actions">
      <slot name="actions" />
    </div>
  </div>
</template>

<script setup>
defineOptions({ name: 'PageHeader' })
</script>

<style scoped>
.page-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--spacing-md) var(--spacing-lg);
  flex-wrap: wrap;
  width: 100%;
}

.page-header__heading {
  flex: 1 1 auto;
  min-width: 0;
  overflow-wrap: anywhere;
}

.page-header__title {
  margin: 0;
  font-size: var(--page-title-size);
  font-weight: 600;
  line-height: 1.3;
  color: inherit;
}

.page-header__context {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  margin-top: var(--spacing-xs);
  gap: var(--spacing-xs) var(--spacing-md);
  color: var(--mower-text-secondary);
  font-size: 13px;
  line-height: 1.5;
}

.page-header__actions {
  flex: 0 0 auto;
  display: flex;
  flex-wrap: wrap;
  min-width: 0;
  max-width: 100%;
  align-items: center;
  gap: var(--spacing-sm);
}

@media (max-width: 640px) {
  .page-header {
    row-gap: var(--spacing-sm);
  }
}
</style>
