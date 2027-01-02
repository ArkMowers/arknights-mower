import { globSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { expect, it } from 'vitest'
import { camelize, capitalize } from 'vue'
import { babelParse, parse, walk } from 'vue/compiler-sfc'

const ui = fileURLToPath(new URL('..', import.meta.url))

// These components render their title prop as a visible heading.
const headings = new Set([
  'NAlert',
  'NCard',
  'NCollapseItem',
  'NDrawerContent',
  'NModal',
  'CrossPageResults',
  'DeferredSettingsPanel',
  'FormLoadNotice',
  'MasteryMaterials',
  'NavigationOrderDialog',
  'RecruitDrawer',
  'SettingsGroup',
  'StatusNotification',
  'TaskFields',
  'WindowTitlebar'
])

function component(source) {
  const { descriptor, errors } = parse(source)
  expect(errors).toEqual([])
  const nodes = []
  function visit(node) {
    if (node.tag) nodes.push(node)
    node.children?.forEach(visit)
  }
  if (descriptor.template) visit(descriptor.template.ast)
  return { nodes, scripts: [descriptor.script, descriptor.scriptSetup].filter(Boolean) }
}

const keyName = ({ key }) => key?.name ?? key?.value
const titleProp = (object) => object?.properties?.find((p) => /^title$/i.test(keyName(p)))

function bindsTitle({ name, arg, exp }) {
  if (name !== 'bind') return name.toLowerCase() === 'title'
  if (arg) return /^title$/i.test(arg.isStatic ? arg.content : arg.ast?.value)
  return titleProp(exp?.ast)
}

// Menu props and h() can put hints directly on DOM nodes, bypassing the template.
function scriptTitles({ content, loc }) {
  if (!/\btitle\b/i.test(content)) return []
  const ast = babelParse(content, {
    sourceType: 'module',
    startLine: loc?.start.line ?? 1,
    plugins: ['typescript', 'jsx']
  })
  const hits = []
  function check(props, owner) {
    const title = titleProp(props)
    if (title) hits.push(`${title.loc.start.line} ${owner}`)
  }
  walk(ast, {
    enter(node) {
      if (node.type === 'CallExpression' && node.callee.name === 'h') {
        const [tag, props] = node.arguments
        if (tag?.type === 'StringLiteral') check(props, `h('${tag.value}')`)
      }
      if (node.type === 'ObjectExpression' && node.properties.some((p) => keyName(p) === 'label')) {
        check(node.properties.find((p) => keyName(p) === 'props')?.value, 'menu props')
      }
      if (node.type === 'VariableDeclarator' && /NodeProps$/i.test(node.id.name)) {
        check(node.init?.body, node.id.name)
      }
      if (node.type === 'FunctionDeclaration' && /NodeProps$/i.test(node.id?.name)) {
        for (const statement of node.body.body) check(statement.argument, node.id.name)
      }
    }
  })
  return hits
}

// The update panels switch to a plain div in compact mode and omit the card heading.
function cardHeading(props, title) {
  const tag = props.find((p) => p.arg?.content === 'is')?.exp?.ast
  const value = title.exp?.ast
  return (
    tag?.alternate?.name === 'NCard' &&
    tag.test.name &&
    tag.test.name === value?.test?.name &&
    value.consequent.name === 'undefined'
  )
}

function nativeTitles(source, file = 'probe.vue') {
  if (!/\btitle\b/i.test(source)) return []
  if (!file.endsWith('.vue')) return scriptTitles({ content: source })
  const { nodes, scripts } = component(source)
  const hits = scripts.flatMap(scriptTitles)
  for (const { tag, props, loc } of nodes) {
    if (headings.has(capitalize(camelize(tag)))) continue
    if (tag === 'title') hits.push(`${loc.start.line} <title>`)
    const title = props.find(bindsTitle)
    if (!title || (tag === 'component' && cardHeading(props, title))) continue
    hits.push(`${title.loc.start.line} <${tag}>`)
  }
  return hits
}

it('uses data-tip for plain hints in both apps', () => {
  const files = globSync('{src,manager}/**/*.{vue,js,ts}', {
    cwd: ui,
    exclude: ['src/riic/vendor/**', '**/*.test.*', '**/*.spec.*']
  })
  const hits = files.flatMap((file) =>
    nativeTitles(readFileSync(join(ui, file), 'utf8'), file).map((hit) => `${file}:${hit}`)
  )
  expect(hits).toEqual([])
})

it('finds native hints inside components with visible headings', () => {
  const hits = nativeTitles(`<template>
    <n-modal title="提示">
      <button title="关闭"><svg><title>关闭</title></svg></button>
      <n-button :title="label" />
      <SessionLink v-bind:title="label" />
      <div v-bind="{ title: label }" />
      <SettingsGroup :title="heading"><span :data-tip="help" /></SettingsGroup>
      <component :is="compact ? 'div' : NCard" :title="compact ? undefined : heading" />
      <component :is="compact ? 'div' : NCard" title="原生提示" />
      <NCard title="标题" />
      <settings-group :title="heading" />
    </n-modal>
  </template>`)
  expect(hits).toEqual([
    '3 <button>',
    '3 <title>',
    '4 <n-button>',
    '5 <SessionLink>',
    '6 <div>',
    '9 <component>'
  ])
})

it('distinguishes menu and link attributes from page and data titles', () => {
  const hits = nativeTitles(`<script setup>
    document.title = page.title
    const group = { title: '分组' }
    const options = [{ label: '启动', props: { title: hint } }]
    const menuNodeProps = (option) => ({ title: option.description })
    const download = () => h('a', { 'title': '下载' })
  </script>`)
  expect(hits).toEqual(['4 menu props', '5 menuNodeProps', "6 h('a')"])
})

it.each(['src/App.vue', 'manager/ManagerApp.vue'])('%s mounts one HoverTips', (file) => {
  const { nodes } = component(readFileSync(join(ui, file), 'utf8'))
  expect(nodes.filter((node) => node.tag === 'HoverTips')).toHaveLength(1)
})
