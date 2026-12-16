import { NTag } from 'naive-ui'
import { h } from 'vue'
import { itemIconUrl } from '@/utils/itemIconUrl'

// 物品下拉的选项和标签带上物品图标。没有图标的名称（例如自定义的关键词）不显示图片，只显示文字。
// 选项写有 item 时显示这个物品的图标：例如加工站的几种家具零件配方，名称不同，产物都是家具零件。
function itemIcon(name, size) {
  return h('img', {
    src: itemIconUrl(name),
    alt: '',
    loading: 'lazy',
    decoding: 'async',
    style: { width: `${size}px`, height: `${size}px`, flex: 'none', objectFit: 'contain' },
    onError: (event) => {
      event.target.style.display = 'none'
    }
  })
}

function itemName(option) {
  return String(option?.label ?? option?.value ?? '')
}

const iconName = (option) => option?.item || itemName(option)

export function renderItemLabel(option) {
  const name = itemName(option)
  // 材料档位等不是具体物品的选项只显示文字。
  if (option?.plain || typeof option?.value === 'number' || option?.type === 'group') return name
  // 以中线对齐：图标在前时，行内块的基线是图片的底边，整块会偏上，在选择框中不居中。
  return h(
    'span',
    {
      style: {
        display: 'inline-flex',
        alignItems: 'center',
        gap: '8px',
        minWidth: 0,
        verticalAlign: 'middle'
      }
    },
    [
      itemIcon(iconName(option), 22),
      h('span', { style: { overflow: 'hidden', textOverflow: 'ellipsis' } }, name)
    ]
  )
}

export function renderItemTag({ option, handleClose }) {
  const name = itemName(option)
  const plain = option?.plain || typeof option?.value === 'number'
  return h(
    NTag,
    {
      round: true,
      closable: true,
      style: { padding: '0 8px 0 4px' },
      onClose: (event) => {
        event.stopPropagation()
        handleClose()
      }
    },
    {
      default: () =>
        h('span', { style: { display: 'inline-flex', alignItems: 'center', gap: '4px' } }, [
          plain ? null : itemIcon(iconName(option), 18),
          name
        ])
    }
  )
}
