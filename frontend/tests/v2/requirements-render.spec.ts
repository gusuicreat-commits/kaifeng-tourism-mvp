import { expect, test } from '@playwright/test'
import { readFile } from 'node:fs/promises'
import ts from 'typescript'
import * as Vue from 'vue'
import { compileScript, parse } from 'vue/compiler-sfc'
import { draftState, emptyFormFields, fieldChange, formFieldStatus } from '../../src/v2/requirements'
import { fieldLabel } from '../../src/v2/utils'

test('the field card waits for change before reading checkboxes and selects', async () => {
  const filename = 'FieldCard.vue'
  const source = await readFile(new URL(`../../src/v2/components/${filename}`, import.meta.url), 'utf8')
  const { descriptor } = parse(source, { filename })
  const compiled = compileScript(descriptor, { id: filename, inlineTemplate: true })
  const { outputText } = ts.transpileModule(compiled.content, {
    compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS },
  })
  const modules = { vue: Vue, '../requirements': { formFieldStatus }, '../utils': { fieldLabel } }
  const exports: { default?: Vue.Component } = {}
  class Input {
    constructor(readonly type: string) {}
  }
  class Select {}
  new Function('require', 'exports', 'HTMLInputElement', 'HTMLSelectElement', outputText)(
    (name: keyof typeof modules) => modules[name], exports, Input, Select,
  )

  const handlers: Record<string, (event?: { target: Input | Select }) => void> = {}
  const renderer = Vue.createRenderer<{ tag: string }, { tag: string }>({
    createElement: (tag) => ({ tag }),
    createText: () => ({ tag: '#text' }),
    createComment: () => ({ tag: '#comment' }),
    setText() {}, setElementText() {}, insert() {}, remove() {},
    parentNode: () => null, nextSibling: () => null,
    patchProp(element, key, _previous, value) {
      if (element.tag === 'fieldset' && (key === 'onInput' || key === 'onChange')) handlers[key] = value
    },
  })
  const field = emptyFormFields().transport_modes
  const edits: unknown[] = []
  const app = renderer.createApp(exports.default!, {
    name: 'transport_modes', field, required: true, valid: true,
    onEdit: () => edits.push(fieldChange('transport_modes', { ...field, state: draftState('transport_modes', field.value) })),
  })
  app.mount({ tag: 'root' })
  handlers.onInput({ target: new Input('checkbox') })
  handlers.onInput({ target: new Select() })
  expect(edits).toEqual([])
  field.value = ['walk']
  handlers.onChange()
  expect(edits).toMatchObject([{ state: 'value', value: ['walk'] }])
  field.value = []
  handlers.onChange()
  expect(edits[1]).toMatchObject({ state: 'unset', value: null })
  handlers.onInput({ target: new Input('number') })
  expect(edits).toHaveLength(3)
  app.unmount()
})
