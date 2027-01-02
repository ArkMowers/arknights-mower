import { afterEach, expect, it, vi } from 'vitest'
import { publicAsset } from './publicAsset'

afterEach(() => vi.unstubAllGlobals())

it('uses the selected build for encoded and relative public names', () => {
  const url = 'https://mower.231240092.xyz/files/avatar.webp'
  vi.stubGlobal('window', { __MOWER_PUBLIC_ASSETS__: { '/avatar/阿米娅.webp': url } })
  expect(publicAsset('/avatar/' + encodeURIComponent('阿米娅') + '.webp')).toBe(url)
  expect(publicAsset('avatar/阿米娅.webp')).toBe(url)
})

it('preserves the desktop asset path', () => {
  vi.stubGlobal('window', {})
  expect(publicAsset('/bg.webp')).toBe('/bg.webp')
})

it('resolves relative names from the site root on nested pages', () => {
  vi.stubGlobal('window', {})
  // /tasks/workshop 等两级地址下，相对路径会被解析到 /tasks/avatar/…，后端没有这些文件。
  expect(publicAsset('avatar/阿米娅.webp')).toBe('/avatar/阿米娅.webp')
  expect(publicAsset('https://example.com/a.webp')).toBe('https://example.com/a.webp')
  expect(publicAsset('data:image/png;base64,AAAA')).toBe('data:image/png;base64,AAAA')
})
