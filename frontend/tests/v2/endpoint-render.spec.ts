import { expect, test } from '@playwright/test'
import { readFile } from 'node:fs/promises'
import { mock } from 'node:test'
import ts from 'typescript'
import * as Vue from 'vue'
import { compileScript, parse } from 'vue/compiler-sfc'
import { gcjPoint, type MapPoint } from '../../src/v2/endpoint'

type RenderNode = {
  tag: string
  props: Record<string, unknown>
  parent: RenderNode | null
  children: RenderNode[]
}

function node(tag: string): RenderNode {
  return Vue.markRaw({ tag, props: {}, parent: null, children: [] })
}

function remove(child: RenderNode) {
  if (child.parent) child.parent.children.splice(child.parent.children.indexOf(child), 1)
  child.parent = null
}

const renderer = Vue.createRenderer<RenderNode, RenderNode>({
  createElement: node,
  createText: () => node('#text'),
  createComment: () => node('#comment'),
  setText() {},
  setElementText() {},
  patchProp: (element, key, _previous, value) => { element.props[key] = value },
  insert(child, parent, anchor) {
    remove(child)
    const index = anchor ? parent.children.indexOf(anchor) : parent.children.length
    parent.children.splice(index, 0, child)
    child.parent = parent
  },
  remove,
  parentNode: (child) => child.parent,
  nextSibling: (child) => child.parent?.children[child.parent.children.indexOf(child) + 1] ?? null,
})

test('EndpointMap keeps SDK classes and moves the existing map when point changes', async () => {
  const filename = 'EndpointMap.vue'
  const source = await readFile(new URL(`../../src/v2/components/${filename}`, import.meta.url), 'utf8')
  const { descriptor } = parse(source, { filename })
  const compiled = compileScript(descriptor, { id: filename, inlineTemplate: true })
  const { outputText } = ts.transpileModule(compiled.content, {
    compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS },
  })
  const setPosition = mock.fn(), setCenter = mock.fn(), destroy = mock.fn()
  const containers: RenderNode[] = []
  const sdk = {
    Map: class {
      constructor(container: RenderNode) {
        containers.push(container)
        container.props.class = `${container.props.class ?? ''} amap-container`.trim()
      }
      on(event: string, handler: () => void) { if (event === 'complete') queueMicrotask(handler) }
      add() {}
      setCenter = setCenter
      destroy = destroy
    },
    Marker: class {
      on() {}
      setPosition = setPosition
    },
  }
  const modules = { vue: Vue, '../amap': { loadAmap: async () => sdk }, '../endpoint': { gcjPoint } }
  const exports: { default?: Vue.Component } = {}
  class Observer {
    observe() {}
    disconnect() {}
  }
  new Function('require', 'exports', 'ResizeObserver', outputText)(
    (name: keyof typeof modules) => modules[name], exports, Observer,
  )
  const point = Vue.ref<MapPoint>([114.35, 34.8])
  const root = node('root')
  const app = renderer.createApp({ render: () => Vue.h(exports.default!, { point: point.value }) })
  app.mount(root)
  try {
    await new Promise(setImmediate)
    const container = containers[0]
    const sdkClass = container.props.class
    expect(sdkClass).toMatch(/\bamap-container\b/)
    expect(container.parent?.props.style).toEqual({ isolation: 'isolate' })
    const button = root.children.find((child) => child.tag === 'button')!
    const togglePicking = button.props.onClick as () => void
    togglePicking()
    await Vue.nextTick()
    expect(button.props['aria-pressed']).toBe(true)
    expect(container.props.class).toBe(sdkClass)
    togglePicking()
    await Vue.nextTick()
    expect(container.props.class).toBe(sdkClass)

    point.value = [114.36, 34.81]
    await Vue.nextTick()
    expect(containers).toHaveLength(1)
    expect(setCenter.mock.calls.map(({ arguments: args }) => args)).toEqual([[point.value]])
    expect(setPosition.mock.calls.map(({ arguments: args }) => args)).toEqual([[point.value]])
    expect(destroy.mock.callCount()).toBe(0)
  } finally {
    app.unmount()
  }
  expect(destroy.mock.callCount()).toBe(1)
})
