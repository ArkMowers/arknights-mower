import { createRouter, createWebHistory } from 'vue-router'
import { redirectLegacyHash, routes } from '@/routes'
import { sessionLocation } from '@/utils/sessionNavigation'

import { consumeRelayLinkToken } from '@/utils/instanceToken'

// Remove the credential before Vue Router captures the initial address.
consumeRelayLinkToken()
const router = createRouter({
  history: createWebHistory(),
  routes
})

router.beforeEach((to, from) => {
  const destination = sessionLocation(to, from)
  if (destination !== to) return destination
  return redirectLegacyHash(to)
})

export default router
