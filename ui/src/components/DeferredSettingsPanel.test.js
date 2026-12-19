import { createRenderer, h, nextTick, reactive, ssrContextKey } from 'vue'
import { routeLocationKey } from 'vue-router'
import { expect, it, vi } from 'vitest'
import DeferredSettingsPanel from './DeferredSettingsPanel.vue'

it.each([
  ['income', '#income'],
  ['yituliu', '#skland-accounts']
])('loads an offscreen %s panel when the route targets its anchor', async (anchor, initialHash) => {
  const observe = vi.fn()
  const disconnect = vi.fn()
  const ownerDocument = {
    defaultView: {
      IntersectionObserver: class {
        observe = observe
        disconnect = disconnect
      }
    }
  }
  const renderer = createRenderer({
    createElement: () => ({ ownerDocument }),
    createComment: () => ({}),
    patchProp() {},
    insert() {},
    remove() {},
    parentNode: () => null,
    nextSibling: () => null
  })
  const load = vi.fn(() => new Promise(() => {}))
  const route = reactive({ hash: initialHash })
  const panel = {
    ...DeferredSettingsPanel,
    setup(props, context) {
      const { host } = DeferredSettingsPanel.setup(props, context)
      return () => h('div', { ref: host })
    }
  }
  const app = renderer.createApp(panel, { anchor, load, title: anchor })
  app.provide(ssrContextKey, { modules: new Set() })
  app.provide(routeLocationKey, route)
  app.mount({})
  try {
    if (initialHash !== `#${anchor}`) {
      expect(observe).toHaveBeenCalledOnce()
      expect(load).not.toHaveBeenCalled()
      route.hash = `#${anchor}`
      await nextTick()
      expect(disconnect).toHaveBeenCalledOnce()
    } else {
      expect(observe).not.toHaveBeenCalled()
    }
    expect(load).toHaveBeenCalledOnce()
  } finally {
    app.unmount()
  }
})
