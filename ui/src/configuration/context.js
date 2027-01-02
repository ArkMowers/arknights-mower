import { computed } from 'vue'
import { useConfigStore } from '@/stores/config'
import { useMowerStore } from '@/stores/mower'
import { isRelayPage } from '@/utils/instanceToken'
import { configurationContext } from './catalog'

// 当前实例的运行环境：多开管理器、Android 应用和远程访问页各自接管部分设置。
export function useConfigurationContext() {
  const config = useConfigStore()
  const mower = useMowerStore()
  const relay = isRelayPage()
  return computed(() =>
    configurationContext(config, { relay, updatesEnabled: mower.updates_enabled })
  )
}
