import { readdirSync, readFileSync } from 'node:fs'
import { join, relative } from 'node:path'
import { fileURLToPath } from 'node:url'
import { compileStyle, parse } from '@vue/compiler-sfc'
import { describe, expect, it } from 'vitest'

const source = fileURLToPath(new URL('.', import.meta.url))

function vueFiles(directory = source) {
  return readdirSync(directory, { withFileTypes: true }).flatMap((entry) => {
    const path = join(directory, entry.name)
    if (entry.isDirectory()) return vueFiles(path)
    return entry.name.endsWith('.vue') ? [path] : []
  })
}

function splitSelectors(prelude) {
  const selectors = []
  let depth = 0
  let start = 0
  for (let index = 0; index < prelude.length; index++) {
    const character = prelude[index]
    if (character === '(' || character === '[') depth++
    else if (character === ')' || character === ']') depth--
    else if (character === ',' && depth === 0) {
      selectors.push(prelude.slice(start, index).trim())
      start = index + 1
    }
  }
  selectors.push(prelude.slice(start).trim())
  return selectors
}

// Rule selectors of flattened CSS; at-rule preludes are skipped.
function cssSelectors(css) {
  const text = css.replace(/\/\*[\s\S]*?\*\//g, '')
  return [...text.matchAll(/([^{};]+)\{/g)]
    .map((match) => match[1].trim())
    .filter((prelude) => prelude && !prelude.startsWith('@'))
    .flatMap(splitSelectors)
}

// The scoped style compiler keeps only the :global() part of a selector.
function partialGlobal(selector) {
  const start = selector.indexOf(':global(')
  if (start < 0) return false
  let depth = 0
  for (let index = start + ':global'.length; index < selector.length; index++) {
    if (selector[index] === '(') depth++
    else if (selector[index] === ')' && --depth === 0) {
      return selector.slice(0, start).trim() !== '' || selector.slice(index + 1).trim() !== ''
    }
  }
  return true
}

describe('scoped :global() selectors', () => {
  it('put the whole selector inside :global() in every scoped style', () => {
    const offenders = []
    for (const file of vueFiles()) {
      const { descriptor } = parse(readFileSync(file, 'utf8'), { filename: file })
      for (const style of descriptor.styles.filter((block) => block.scoped)) {
        const { code, errors } = compileStyle({
          source: style.content,
          filename: file,
          id: 'data-v-scan',
          preprocessLang: style.lang
        })
        expect(errors, file).toEqual([])
        for (const selector of cssSelectors(code).filter(partialGlobal)) {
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
    ['.x .y', false]
  ])('classifies %j', (selector, partial) => {
    expect(partialGlobal(selector)).toBe(partial)
  })

  it('reads selectors from flattened rules, lists and media queries', () => {
    expect(
      cssSelectors('/* a{b} */ .a, :global(.b) .c { x: 1 }\n@media (width > 1px) { .d { y: 2 } }')
    ).toEqual(['.a', ':global(.b) .c', '.d'])
  })
})
