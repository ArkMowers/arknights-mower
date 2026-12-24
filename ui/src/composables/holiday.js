import { computed, inject, onBeforeUnmount, onMounted, provide, ref, toValue } from 'vue'

const holidayKey = Symbol('holiday')

function calendarHoliday() {
  const date = new Date()
  const month = date.getMonth() + 1
  const day = date.getDate()
  if ((month === 10 && day >= 24) || (month === 11 && day === 1)) return 'halloween'
  if (month === 12 && day >= 24 && day <= 26) return 'christmas'
  return null
}

export function provideHoliday(halloweenMode, christmasMode) {
  const season = ref(calendarHoliday())
  const active = computed(() => {
    const halloween = toValue(halloweenMode)
    const christmas = toValue(christmasMode)
    if (christmas === 'on') return 'christmas'
    if (halloween === 'on') return 'halloween'
    if (season.value === 'christmas' && christmas !== 'off') return 'christmas'
    if (season.value === 'halloween' && halloween !== 'off') return 'halloween'
    return null
  })
  let midnightTimer = null

  function refresh() {
    season.value = calendarHoliday()
    const nextMidnight = new Date()
    nextMidnight.setHours(24, 0, 0, 0)
    clearTimeout(midnightTimer)
    midnightTimer = setTimeout(refresh, Math.max(1, nextMidnight.getTime() - Date.now()))
  }

  function onVisibilityChange() {
    if (globalThis.document?.visibilityState === 'visible') refresh()
  }

  onMounted(() => {
    refresh()
    globalThis.document?.addEventListener?.('visibilitychange', onVisibilityChange)
  })
  onBeforeUnmount(() => {
    clearTimeout(midnightTimer)
    globalThis.document?.removeEventListener?.('visibilitychange', onVisibilityChange)
  })
  provide(holidayKey, active)
  return active
}

export function useHoliday() {
  return inject(holidayKey, () => computed(calendarHoliday), true)
}
