// ESLint checks only the texts of the UI (see docs/development.md, "Texts of
// the UI"): no text a user reads written inline in a template, every id used
// is in the English catalogue, and the catalogue's messages are valid.  It is
// not a style check.
import vueI18n from '@intlify/eslint-plugin-vue-i18n'
import * as jsoncParser from 'jsonc-eslint-parser'
import tseslint from 'typescript-eslint'
import vueParser from 'vue-eslint-parser'

// Unit symbols and names are the same in every language; everything else
// with a letter in it is text.
const UNITS = ['W', 'kW', 'kWh', 'Wh', 'MWh', 'V', 'A', 'K', '°C', '°F', '%', '€', 'ct', 'ct/kWh', '€/kWh', 'km', 'mi', 'kWh/100 km']
const NAMES = ['Nornwatt', 'Home Assistant', 'GitHub', 'MQTT']

export default [
  { ignores: ['src/components/ui/**/index.ts'] },
  {
    files: ['src/**/*.vue'],
    languageOptions: { parser: vueParser, parserOptions: { parser: tseslint.parser, sourceType: 'module' } },
  },
  {
    files: ['src/**/*.ts'],
    languageOptions: { parser: tseslint.parser, sourceType: 'module' },
  },
  {
    files: ['src/**/*.json'],
    languageOptions: { parser: jsoncParser },
  },
  {
    files: ['src/**/*.{vue,ts,json}'],
    ignores: ['src/**/*.test.ts'],
    plugins: { '@intlify/vue-i18n': vueI18n },
    settings: {
      'vue-i18n': {
        localeDir: {
          pattern: './src/i18n/locales/*/*.json',
          localeKey: 'path',
          localePattern: /^.*\/(?<locale>[A-Za-z0-9-_]+)\/[^/]+\.json$/,
        },
        messageSyntaxVersion: '^11.0.0',
      },
    },
    rules: {
      '@intlify/vue-i18n/no-raw-text': ['error', {
        // Text without a letter (numbers, "—", "·", "→") is not language.
        ignorePattern: '^[^\\p{L}]*$',
        ignoreText: [...UNITS, ...NAMES],
        attributes: {
          '/.+/': ['title', 'aria-label', 'aria-description', 'aria-placeholder', 'aria-roledescription', 'aria-valuetext', 'placeholder', 'alt', 'label', 'description', 'text', 'hint', 'empty-text', 'tooltip', 'heading', 'subtitle'],
        },
      }],
      '@intlify/vue-i18n/no-missing-keys': 'error',
      '@intlify/vue-i18n/valid-message-syntax': ['error', { allowNotString: false }],
      '@intlify/vue-i18n/no-html-messages': 'error',
    },
  },
]
