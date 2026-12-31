import { fileURLToPath } from 'node:url'
import { defineConfig, globalIgnores, includeIgnoreFile } from 'eslint/config'
import js from '@eslint/js'
import vue from 'eslint-plugin-vue'
import globals from 'globals'
import tsParser from '@typescript-eslint/parser'
import tsPlugin from '@typescript-eslint/eslint-plugin'
import oxlint from './.oxlintrc.json' with { type: 'json' }

export default defineConfig(
  includeIgnoreFile(fileURLToPath(new URL('./.gitignore', import.meta.url))),
  globalIgnores(['**/.*']),
  {
    files: ['**/*.vue'],
    extends: [js.configs.recommended, vue.configs['flat/essential']],
    languageOptions: {
      globals: globals.browser,
      parserOptions: { parser: { ts: tsParser } }
    },
    plugins: { '@typescript-eslint': tsPlugin },
    rules: {
      'no-restricted-imports': oxlint.rules['no-restricted-imports'],
      'no-unexpected-multiline': 'off',
      'no-unused-vars': 'off',
      '@typescript-eslint/no-unused-vars': 'error'
    }
  }
)
