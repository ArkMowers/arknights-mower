import { readdirSync, readFileSync } from 'node:fs'
import { join, relative } from 'node:path'
import { fileURLToPath } from 'node:url'
import selectorParser from 'postcss-selector-parser'
import { describe, expect, it } from 'vitest'
import { compileStyle, parse } from 'vue/compiler-sfc'

const source = fileURLToPath(new URL('.', import.meta.url))

function vueFiles(directory = source) {
  return readdirSync(directory, { withFileTypes: true }).flatMap((entry) => {
    const path = join(directory, entry.name)
    if (entry.isDirectory()) return vueFiles(path)
    return entry.name.endsWith('.vue') ? [path] : []
  })
}

function partialGlobalSelectors(source, filename = 'probe.vue', preprocessLang) {
  const { rawResult, errors } = compileStyle({
    source,
    filename,
    id: 'data-v-scan',
    preprocessLang
  })
  expect(errors, filename).toEqual([])
  const offenders = []
  const parser = selectorParser()
  rawResult.root.walkRules((rule) => {
    for (const selector of parser.astSync(rule.selector).nodes) {
      const globals = []
      selector.walkPseudos((pseudo) => {
        if (pseudo.value === ':global' && pseudo.nodes?.length) globals.push(pseudo)
      })
      const parts = selector.nodes.filter((node) => node.type !== 'comment')
      if (globals.some((pseudo) => parts.length !== 1 || parts[0] !== pseudo)) {
        offenders.push(selector.toString().trim())
      }
    }
  })
  return offenders
}

describe('scoped :global() selectors', () => {
  it('put the whole selector inside :global() in every scoped style', () => {
    const offenders = []
    for (const file of vueFiles()) {
      const { descriptor } = parse(readFileSync(file, 'utf8'), { filename: file })
      for (const style of descriptor.styles.filter((block) => block.scoped)) {
        for (const selector of partialGlobalSelectors(style.content, file, style.lang)) {
          offenders.push(`${relative(source, file)}: ${selector.replace(/\s+/g, ' ')}`)
        }
      }
    }
    expect(offenders).toEqual([])
  })

  it('matches the compiler, which drops the rest of a partial :global() selector', () => {
    const { code } = compileStyle({
      source: ':global(.x) .y { color: red; }',
      filename: 'probe.vue',
      id: 'data-v-probe',
      scoped: true
    })
    expect(code.replace(/\s+/g, ' ').trim()).toBe('.x { color: red; }')
  })

  it.each([
    [':global(.x) .y', true],
    ['.y :global(.x)', true],
    ['.y:global(.x)', true],
    [':global(.x .y)', false],
    [":global(html[data-mower-theme='dark'] .x:not(.y))", false],
    [':global(\n  .x > .y\n)', false],
    [':global(.x) [data-copy=";{}"]', true],
    [':global(.x[data-copy="("])', false],
    ['[data-copy=":global("]', false],
    ['.x .y', false]
  ])('classifies %j', (selector, partial) => {
    expect(partialGlobalSelectors(`${selector} { color: red; }`)).toEqual(partial ? [selector] : [])
  })

  it('finds partial selectors in lists and media queries', () => {
    expect(
      partialGlobalSelectors(
        '/* a{b} */ .a, :global(.b) .c { x: 1 }\n@media (width > 1px) { .d :global(.e) { y: 2 } }'
      )
    ).toEqual([':global(.b) .c', '.d :global(.e)'])
  })
})
