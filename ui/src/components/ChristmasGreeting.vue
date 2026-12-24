<template>
  <div class="christmas-greeting" aria-hidden="true">
    <span>冰原信使</span>
  </div>
</template>

<style scoped>
.christmas-greeting {
  display: flex;
  align-items: center;
  justify-content: center;
  flex: 0 1 min(54%, 540px);
  height: 36px;
  min-width: 0;
  gap: 12px;
  margin: -7px 0 0 auto;
  pointer-events: none;
  user-select: none;
}
.christmas-greeting::before,
.christmas-greeting::after {
  content: '';
  flex: 1;
  height: 100%;
  background: url('../assets/christmas/garland.svg') top center / 100% auto no-repeat;
}
.christmas-greeting::after {
  transform: scaleX(-1);
}
.christmas-greeting span {
  color: var(--christmas-berry);
  font:
    600 13px/22px 'STSong',
    'SimSun',
    serif;
  white-space: nowrap;
  letter-spacing: 0.22em;
}
.app-menu-header .christmas-greeting {
  flex-basis: min(65%, 540px);
  margin: 0 12px 0 auto;
}
@container christmas-title (width < 485px) {
  .christmas-greeting {
    display: none;
  }
}
@media (max-width: 540px) {
  .app-menu-header .christmas-greeting {
    gap: 6px;
  }
  .app-menu-header .christmas-greeting::before {
    display: none;
  }
  .app-menu-header .christmas-greeting span {
    font-size: 12px;
    letter-spacing: 0.08em;
  }
}
@media (max-width: 310px) {
  .app-menu-header .christmas-greeting span {
    display: none;
  }
}
</style>
