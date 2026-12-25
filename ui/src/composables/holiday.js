import { computed, inject, onBeforeUnmount, onMounted, provide, ref, toValue } from 'vue'

const holidayKey = Symbol('holiday')

function calendarHoliday(date) {
  const month = date.getMonth() + 1
  const day = date.getDate()
  if ((month === 10 && day >= 24) || (month === 11 && day === 1)) return 'halloween'
  if (month === 12 && day >= 24 && day <= 26) return 'christmas'
  return null
}

export function provideHoliday(halloweenMode, christmasMode) {
  const season = ref(calendarHoliday(new Date()))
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
    // 刷新期间也可能跨过午夜，节日和下次切换时间按同一天计算。
    const now = new Date()
    season.value = calendarHoliday(now)
    const nextMidnight = now.setHours(24, 0, 0, 0)
    clearTimeout(midnightTimer)
    midnightTimer = setTimeout(refresh, Math.max(1, nextMidnight - Date.now()))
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
  return inject(holidayKey, () => computed(() => calendarHoliday(new Date())), true)
}
