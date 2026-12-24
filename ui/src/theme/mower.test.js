import { describe, expect, it } from 'vitest'
import { darkTheme, lightTheme } from 'naive-ui'

import {
  mowerDarkCssVariables,
  mowerDarkThemeOverrides,
  mowerLightCssVariables,
  mowerLightThemeOverrides
} from './mower'
import { corner } from './corner'

const nativeCommonTokens = [
  'primaryColor',
  'primaryColorHover',
  'primaryColorPressed',
  'primaryColorSuppl',
  'successColor',
  'successColorHover',
  'successColorPressed',
  'successColorSuppl',
  'warningColor',
  'warningColorHover',
  'warningColorPressed',
  'warningColorSuppl',
  'errorColor',
  'errorColorHover',
  'errorColorPressed',
  'errorColorSuppl',
  'infoColor',
  'infoColorHover',
  'infoColorPressed',
  'infoColorSuppl',
  'bodyColor',
  'cardColor',
  'modalColor',
  'popoverColor',
  'inputColor',
  'actionColor',
  'hoverColor',
  'pressedColor',
  'borderColor',
  'dividerColor',
  'tableColor',
  'tableHeaderColor',
  'tableColorStriped',
  'tabColor',
  'boxShadow1',
  'boxShadow2',
  'boxShadow3'
]

const requiredThemeSections = [
  'Layout',
  'Button',
  'Card',
  'Dialog',
  'Modal',
  'Drawer',
  'Input',
  'Checkbox',
  'Radio',
  'Switch',
  'Select',
  'AutoComplete',
  'Tag',
  'Popover',
  'Dropdown',
  'Tooltip',
  'Message',
  'Notification',
  'Alert',
  'Divider',
  'Collapse',
  'DataTable',
  'DatePicker',
  'List',
  'Slider',
  'Table',
  'Tabs',
  'TimePicker',
  'Upload'
]

const themes = [
  [
    'light',
    lightTheme,
    mowerLightThemeOverrides,
    mowerLightCssVariables,
    { color: '#18181b', textColor: '#fafafa' }
  ],
  [
    'dark',
    darkTheme,
    mowerDarkThemeOverrides,
    mowerDarkCssVariables,
    { color: 'rgb(62, 62, 68)', textColor: 'rgba(255, 255, 255, 0.92)' }
  ]
]

function luminance(hex) {
  const [r, g, b] = hex
    .slice(1)
    .match(/../g)
    .map((pair) => {
      const channel = parseInt(pair, 16) / 255
      return channel <= 0.04045 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4
    })
  return 0.2126 * r + 0.7152 * g + 0.0722 * b
}

describe.each(themes)('Mower %s theme', (_mode, naiveTheme, mowerTheme, cssVariables, tooltip) => {
  it.each(['', 'Focus', 'Hover', 'Pressed'])(
    'keeps solid primary button labels legible in the %s state',
    (state) => {
      const fill = luminance(mowerTheme.Button['color' + state + 'Primary'])
      const text = luminance(mowerTheme.Button['textColor' + state + 'Primary'])
      expect((Math.max(fill, text) + 0.05) / (Math.min(fill, text) + 0.05)).toBeGreaterThanOrEqual(
        4.5
      )
    }
  )

  it('keeps the Naive UI palette and font defaults', () => {
    for (const token of nativeCommonTokens) {
      expect(mowerTheme.common[token]).toBe(naiveTheme.common[token])
    }
    expect(mowerTheme.common).not.toHaveProperty('fontFamily')
    expect(mowerTheme.common).not.toHaveProperty('fontFamilyMono')
  })

  it('covers every visual component used by the frontend', () => {
    expect(Object.keys(mowerTheme)).toEqual(expect.arrayContaining(requiredThemeSections))
  })

  it('only overrides supported Naive UI theme keys', () => {
    for (const [section, values] of Object.entries(mowerTheme)) {
      const validValues =
        section === 'common' ? naiveTheme.common : naiveTheme[section]?.self?.(naiveTheme.common)
      expect(validValues, `missing Naive UI theme section ${section}`).toBeTruthy()

      const { peers = {}, ...selfValues } = values
      for (const [key, value] of Object.entries(selfValues)) {
        expect(validValues, `${section}.${key}`).toHaveProperty(key)
        expect(value, `${section}.${key}`).not.toBeUndefined()
      }

      for (const [peer, peerValues] of Object.entries(peers)) {
        const validPeerValues = naiveTheme[section]?.peers?.[peer]?.self?.(naiveTheme.common)
        expect(validPeerValues, `missing Naive UI peer ${section}.peers.${peer}`).toBeTruthy()
        for (const [key, value] of Object.entries(peerValues)) {
          expect(validPeerValues, `${section}.peers.${peer}.${key}`).toHaveProperty(key)
          expect(value, `${section}.peers.${peer}.${key}`).not.toBeUndefined()
        }
      }
    }
  })

  it('uses progressively larger radii for larger components', () => {
    expect(mowerTheme.Checkbox.borderRadius).toBe('3px')
    expect(mowerTheme.Button.borderRadiusSmall).toBe(corner(6))
    expect(mowerTheme.Input.borderRadius).toBe(corner(8))
    expect(mowerTheme.Alert.borderRadius).toBe(corner(8))
    expect(mowerTheme.Popover.borderRadius).toBe(corner(16))
    expect(mowerTheme.Card.borderRadius).toBe(corner(16))
  })

  it('scales curvature-corner radii through the shared root variable', () => {
    expect(corner(8)).toBe('calc(8px * var(--mower-corner-scale, 1))')
  })

  it('keeps tooltip text legible against its floating surface', () => {
    expect(mowerTheme.Tooltip.color).toBe(tooltip.color)
    expect(mowerTheme.Tooltip.textColor).toBe(tooltip.textColor)
    expect(mowerTheme.Tooltip.peers.Popover).toMatchObject(tooltip)
    // 应用自己的悬停提示（HoverTips）读这几个变量，与 Naive UI 的提示外观一致。
    expect(cssVariables).toMatchObject({
      '--mower-tooltip': tooltip.color,
      '--mower-tooltip-text': tooltip.textColor,
      '--mower-tooltip-shadow': mowerTheme.Tooltip.boxShadow
    })
  })

  it('keeps shadows for floating layers while in-page cards stay flat', () => {
    expect(mowerTheme.Card.boxShadow).toBe('none')
    expect(mowerTheme.Modal.boxShadow).not.toBe('none')
    expect(mowerTheme.Drawer.boxShadow).not.toBe('none')
    expect(mowerTheme.Select.menuBoxShadow).not.toBe('none')
    expect(mowerTheme.Popover.boxShadow).not.toBe('none')
  })

  it('derives custom-page semantic colors from the same theme source', () => {
    expect(cssVariables).toMatchObject({
      '--mower-text': naiveTheme.common.textColorBase,
      '--mower-text-muted': naiveTheme.common.textColor3,
      '--mower-text-secondary': naiveTheme.common.textColor2,
      '--mower-page': mowerTheme.common.bodyColor,
      '--mower-surface': mowerTheme.common.cardColor,
      '--mower-surface-raised': mowerTheme.common.modalColor,
      '--mower-panel-radius': mowerTheme.Card.borderRadius,
      '--mower-shadow-surface': 'none',
      '--mower-shadow-control': 'none',
      '--mower-divider': mowerTheme.common.dividerColor,
      '--mower-primary': mowerTheme.common.primaryColor,
      '--mower-primary-block': mowerTheme.Tag.colorPrimary,
      '--mower-success-text': mowerTheme.Tag.textColorSuccess,
      '--mower-warning-text': mowerTheme.Tag.textColorWarning,
      '--mower-error-text': mowerTheme.Tag.textColorError,
      '--mower-info-text': mowerTheme.Tag.textColorInfo
    })
  })

  it('distinguishes the selected segment from its track by fill', () => {
    expect(mowerTheme.Tabs.colorSegment).not.toBe(mowerTheme.Tabs.tabColorSegment)
    expect(mowerTheme.Tabs.tabColorSegment).toBe(mowerTheme.common.modalColor)
  })
})
