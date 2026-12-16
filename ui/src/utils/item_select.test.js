import { describe, expect, it } from 'vitest'
import { renderItemLabel, renderItemTag } from './item_select'

// 渲染结果中的图片地址和文字。
function parts(vnode) {
  const images = []
  const texts = []
  const visit = (node) => {
    if (node == null || typeof node === 'boolean') return
    if (typeof node === 'string') return texts.push(node)
    if (Array.isArray(node)) return node.forEach(visit)
    if (node.type === 'img') images.push(node.props.src)
    const children = node.children
    if (typeof children?.default === 'function') visit(children.default())
    else visit(children)
  }
  visit(vnode)
  return { images, texts }
}

describe('物品选项和标签的图标', () => {
  it('当期商品类别只显示文字', () => {
    const option = { value: '当期家具', label: '家具', plain: true }
    expect(renderItemLabel(option)).toBe('家具')
    expect(parts(renderItemTag({ option, handleClose() {} }))).toEqual({
      images: [],
      texts: ['家具']
    })
  })

  it('默认显示名称对应的物品图标', () => {
    const tag = parts(renderItemTag({ option: { value: '碳素', label: '碳素' }, handleClose() {} }))
    expect(tag).toEqual({ images: ['/depot/%E7%A2%B3%E7%B4%A0.webp'], texts: ['碳素'] })
  })

  it('选项写有 item 时显示这个物品的图标，名称保持不变', () => {
    const option = { value: '家具零件_碳素组', label: '家具零件（碳素组）', item: '家具零件' }
    const icon = '/depot/%E5%AE%B6%E5%85%B7%E9%9B%B6%E4%BB%B6.webp'
    expect(parts(renderItemTag({ option, handleClose() {} }))).toEqual({
      images: [icon],
      texts: ['家具零件（碳素组）']
    })
    expect(parts(renderItemLabel(option))).toEqual({
      images: [icon],
      texts: ['家具零件（碳素组）']
    })
  })
})
