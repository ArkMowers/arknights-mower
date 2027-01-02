import { ref, toRaw } from 'vue'
import { isRelayPage } from '@/utils/instanceToken'
import axios from 'axios'
import skillBundled from '../../../arknights_mower/data/building_skill.json'
import bufferBundled from '@/pages/basement_skill/buffer.json'

// 基建技能页数据：构建期内联的 JSON 作为内置兜底，运行时优先用资源包下发的版本。
// 模块级 ref 让技能页和干员技能提示共用目录及练度快照，避免重复保存状态。
const skill = ref(skillBundled)
const buffer = ref(bufferBundled)
const snapshot = ref(null)
const defaultFilters = { name: '', description: '', facility: null, ownership: null, status: null }
const filters = ref({ ...defaultFilters })

function resetFilters() {
  filters.value = { ...defaultFilters }
}

let snapshotRequest = null
let loaded = false

// 只比较接口返回的 JSON。最深一层是 operators 中的 skills 或 active_skills 的字段值，
// 遇到更深的结构或键顺序变化时直接采用新快照。
function sameSnapshotValue(left, right, depth = 0) {
  if (Object.is(left, right)) return true
  if (depth >= 5 || !left || !right || typeof left !== 'object' || typeof right !== 'object')
    return false

  if (Array.isArray(left)) {
    if (!Array.isArray(right) || left.length !== right.length) return false
    for (let i = 0; i < left.length; i++) {
      if (!sameSnapshotValue(left[i], right[i], depth + 1)) return false
    }
    return true
  }
  if (
    Object.getPrototypeOf(left) !== Object.prototype ||
    Object.getPrototypeOf(right) !== Object.prototype
  )
    return false

  const keys = Object.keys(left)
  const nextKeys = Object.keys(right)
  if (keys.length !== nextKeys.length) return false
  for (let i = 0; i < keys.length; i++) {
    const key = keys[i]
    if (key !== nextKeys[i] || !sameSnapshotValue(left[key], right[key], depth + 1)) return false
  }
  return true
}

function loadOwnedOperators() {
  if (!snapshotRequest) {
    snapshotRequest = axios
      .get(`${import.meta.env.VITE_HTTP_URL}/basement-skill/operators`)
      .then(({ data }) => {
        // 每次展开提示仍读取练度。内容未变时保留引用，避免重算技能列表和推荐卡片。
        if (!sameSnapshotValue(toRaw(snapshot.value), data)) snapshot.value = data
      })
      .finally(() => {
        snapshotRequest = null
      })
  }
  return snapshotRequest
}

export function useBasementSkill() {
  const load = async () => {
    if (loaded || isRelayPage()) return
    try {
      const [sk, bf] = await Promise.all([
        axios.get(`${import.meta.env.VITE_HTTP_URL}/basement_skill/skill.json`),
        axios.get(`${import.meta.env.VITE_HTTP_URL}/basement_skill/buffer.json`)
      ])
      skill.value = sk.data
      buffer.value = bf.data
      loaded = true // 拉取成功才置位；失败则本次保留内置兜底，下次进入页面会重试
    } catch {
      // 资源包未安装或加载失败：保留内置兜底，下次进入页面再试
    }
  }
  return { skill, buffer, load, snapshot, loadOwnedOperators, filters, resetFilters }
}
