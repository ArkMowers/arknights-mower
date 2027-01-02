import { defineStore } from 'pinia'
import { markRaw } from 'vue'
import axios from 'axios'

const moodApi = import.meta.env.VITE_MOOD_HISTORY_API || import.meta.env.VITE_HTTP_URL || ''
const mainApi = import.meta.env.VITE_HTTP_URL || ''

export const useRecordStore = defineStore('record', () => {
  async function getMoodRatios({ includeWorkRest = true } = {}) {
    const response = await axios.get(`${mainApi}/record/getMoodRatios`, {
      params: { include_work_rest: includeWorkRest }
    })
    // Both pages replace complete reports. Skip the chart's deep watch on the
    // sample arrays while keeping dataset replacement and visibility reactive.
    for (const group of Array.isArray(response.data) ? response.data : []) {
      const chart = group?.moodData
      if (Array.isArray(chart?.labels)) markRaw(chart.labels)
      if (!Array.isArray(chart?.datasets)) continue
      for (const dataset of chart.datasets) {
        if (Array.isArray(dataset?.data)) markRaw(dataset.data)
      }
    }
    return response.data
  }

  // An optional local read-only bridge serves a running packaged Mower without
  // restarting it. In a normal deployment these GETs use the same Flask backend.
  async function getMoodCatalog() {
    const response = await axios.get(`${moodApi}/record/mood-available-operators`)
    return response.data
  }

  async function getMoodSeries(names) {
    if (!Array.isArray(names) || !names.length) return []
    const response = await axios.get(`${moodApi}/record/mood-series`, {
      params: { names: JSON.stringify([...new Set(names)].slice(0, 16)) }
    })
    return response.data
  }

  return { getMoodRatios, getMoodCatalog, getMoodSeries }
})
