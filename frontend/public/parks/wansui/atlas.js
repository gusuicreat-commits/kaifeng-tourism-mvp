;(() => {
  'use strict'
  const $ = (id) => document.getElementById(id)
  const layout = window.parkTerrain
  // Turn coordinates from the documented illustrated plan into normalized relief coordinates.
  function project(xy) {
    const p = layout.projection
    const x = xy[0] * p.sourceScale - p.pivot[0]
    const y = xy[1] * p.sourceScale - p.pivot[1]
    return [
      (p.origin[0] + p.basisX[0] * x + p.basisY[0] * y) / layout.width,
      (p.origin[1] + p.basisX[1] * x + p.basisY[1] * y) / layout.height,
    ]
  }
  const scenes = window.parkPlaces.map((scene) => ({
    ...scene,
    position: scene.xy && project(scene.xy),
  }))
  const atlasFile = window.parkOfflineAsset || ((name) => 'media/' + name)
  const map = $('map'),
    world = $('world'),
    layer = $('markers'),
    dialog = $('detail')
  // Each district is framed as a two-dimensional window on the new relief.
  const districts = {
    west: { center: [430, 444], span: 780, narrowSpan: 625 },
    center: { center: [916, 387], span: 820, narrowSpan: 610 },
    east: { center: [1480, 328], span: 935, narrowSpan: 506 },
  }
  // On a phone, put the full-park names on either side of the miniature landscape.
  const narrowLabels = {
    street: [0.135, 'top'],
    ship: [0.396, 'top'],
    bridge: [0.64, 'top'],
    stage: [0.886, 'top'],
    fairy: [0.34, 'bottom'],
    peach: [0.584, 'bottom'],
    camp: [0.85, 'bottom'],
  }
  const state = {
    zone: innerWidth < 600 ? 'east' : 'all',
    cx: 0.5,
    cy: 0.5,
    factor: 1,
    gates: true,
  }
  let pendingFrame = 0
  let beforeEntry = null
  let transition = 0
  let pendingTransition = null
  const viewer = window.createParkOrbit(atlasFile)
  const clamp = (n, min, max) => Math.max(min, Math.min(max, n))
  function elt(tag, cls, txt) {
    const e = document.createElement(tag)
    if (cls) e.className = cls
    if (txt) e.textContent = txt
    return e
  }
  const { bounds, tileSize } = layout
  const points = scenes
    .filter((s) => s.position)
    .map((s) => ({ ...s, type: 'site' }))
    .concat(
      window.parkFeatures.map(([name, x, y, type, where], i) => ({
        id: 'ref-' + i,
        name,
        position: project([x, y]),
        type,
        where,
      })),
    )
  const eastGate = points.find((point) => point.name === '东大门')
  const markers = points.map((point) => {
    const a = elt('i', 'anchor ' + (point.type === 'gate' ? 'gatepin' : '')),
      l = elt('i', 'leader')
    const btn = elt('button', 'pin ' + (point.type === 'gate' ? 'gatepin' : point.type))
    btn.append(elt('i', 'pin-dot'), document.createTextNode(point.name))
    btn.setAttribute('aria-label', '查看' + point.name)
    btn.dataset.poi = point.id
    btn.addEventListener('click', () => openPlace(point))
    layer.append(l, a, btn)
    return { point, a, l, btn }
  })
  $('eastSilver').onclick = () => openPlace(scenes.find((s) => s.id === 'silver'))
  const arrival = new URLSearchParams(location.search).get('from')
  if (['detail', 'guide'].includes(arrival) && location.protocol !== 'file:') {
    const back = $('backToDetail')
    back.hidden = false
    const path = arrival === 'guide' ? '/guide' : '/item/place:pl_wb_000002'
    back.textContent = arrival === 'guide' ? '← 此行地图' : '← 景区详情'
    back.onclick = () => {
      if (document.referrer.startsWith(location.origin + path)) history.back()
      else location.href = path
    }
  }
  const terrain = atlasFile('park-relief.webp')
  $('terrain').src = terrain
  $('overview').style.backgroundImage = 'url("' + terrain + '")'
  const tileLayer = elt('div', 'terrain-tiles')
  world.append(tileLayer)
  const tileNodes = new Map()
  let tileTimer = 0,
    tileKey = ''
  function queueTiles(iw, ih, left, top, w, h) {
    const density = iw * Math.min(window.devicePixelRatio || 1, 2)
    const level =
      density <= layout.baseWidth * 1.1
        ? null
        : layout.levels.find((entry) => entry.width >= density) ||
          layout.levels[layout.levels.length - 1]
    const z = level?.z || 0
    const { width, height } = level || layout
    const firstX = Math.max(0, Math.floor(((-left / iw) * width) / tileSize))
    const lastX = Math.min(
      Math.ceil(width / tileSize) - 1,
      Math.floor((((w - left) / iw) * width) / tileSize),
    )
    const firstY = Math.max(0, Math.floor(((-top / ih) * height) / tileSize))
    const lastY = Math.min(
      Math.ceil(height / tileSize) - 1,
      Math.floor((((h - top) / ih) * height) / tileSize),
    )
    const key = [z, firstX, lastX, firstY, lastY].join('/')
    if (key === tileKey) return
    tileKey = key
    clearTimeout(tileTimer)
    tileTimer = setTimeout(() => {
      const keep = new Set()
      if (z)
        for (let x = firstX; x <= lastX; x++)
          for (let y = firstY; y <= lastY; y++) {
            const id = z + '/' + x + '-' + y
            keep.add(id)
            if (tileNodes.has(id)) continue
            const image = new Image()
            image.alt = ''
            image.draggable = false
            image.style.visibility = 'hidden'
            image.onload = () => {
              image.style.visibility = 'visible'
            }
            Object.assign(image.style, {
              left: (100 * x * tileSize) / width + '%',
              top: (100 * y * tileSize) / height + '%',
              width: (100 * Math.min(tileSize, width - x * tileSize)) / width + '%',
              height: (100 * Math.min(tileSize, height - y * tileSize)) / height + '%',
            })
            image.src = atlasFile('terrain/' + id + '.webp')
            tileNodes.set(id, image)
            tileLayer.append(image)
          }
      for (const [id, image] of tileNodes)
        if (!keep.has(id)) {
          image.remove()
          tileNodes.delete(id)
        }
    }, 100)
  }
  function size() {
    const w = map.clientWidth
    const h = map.clientHeight
    const base = Math.min(w, (h * layout.width) / layout.height)
    const iw = base * state.factor
    return { w, h, iw, ih: (iw * layout.height) / layout.width, base }
  }
  function clampCenter(dim, span, value) {
    return span <= dim ? 0.5 : clamp(value, dim / (2 * span), 1 - dim / (2 * span))
  }
  function redraw() {
    pendingFrame = 0
    const { w, h, iw, ih } = size()
    state.cx = clampCenter(w, iw, state.cx)
    state.cy = clampCenter(h, ih, state.cy)
    const left = w / 2 - state.cx * iw,
      top = h / 2 - state.cy * ih
    world.style.width = iw + 'px'
    world.style.height = ih + 'px'
    world.style.transform = 'translate(' + left + 'px,' + top + 'px)'
    if (!pendingTransition) queueTiles(iw, ih, left, top, w, h)
    const fit = state.zone === 'all'
    const atlas = $('atlas')
    if (atlas.dataset.fit !== String(fit)) atlas.dataset.fit = String(fit)
    $('eastSilver').hidden =
      !fit &&
      state.zone !== 'east' &&
      (left + iw * eastGate.position[0] < 0 || left + iw * eastGate.position[0] > w)
    const overview = $('overview')
    overview.hidden = fit
    const overviewWindow = $('overviewWindow')
    overviewWindow.style.left = 100 * Math.max(0, -left / iw) + '%'
    overviewWindow.style.top = 100 * Math.max(0, -top / ih) + '%'
    overviewWindow.style.width = 100 * Math.min(1, w / iw) + '%'
    overviewWindow.style.height = 100 * Math.min(1, h / ih) + '%'
    $('plus').disabled = state.factor >= 12
    $('minus').disabled = state.factor <= 1

    const footprints = Object.fromEntries(
      Object.entries(bounds).map(([id, [x, y, bw, bh]]) => [
        id,
        {
          x: left + (x * iw) / layout.width,
          y: top + (y * ih) / layout.height,
          w: (bw * iw) / layout.width,
          h: (bh * ih) / layout.height,
        },
      ]),
    )
    const occupied = Object.values(footprints)
    const mr = map.getBoundingClientRect()
    for (const control of chrome) {
      if (control.hidden) continue
      const r = control.getBoundingClientRect()
      occupied.push({
        x: r.left - mr.left,
        y: r.top - mr.top,
        w: r.width,
        h: r.height,
      })
    }
    const collide = (x, y, bw, bh) =>
      x < 3 ||
      y < 3 ||
      x + bw > w - 3 ||
      y + bh > h - 3 ||
      occupied.some(
        (r) => x < r.x + r.w + 3 && x + bw + 3 > r.x && y < r.y + r.h + 2 && y + bh + 2 > r.y,
      )
    const labelSizeKey = w + '/' + (fit && w < 580)
    for (const marker of markers) {
      const { point, a, l, btn } = marker
      const x = left + point.position[0] * iw
      const y = top + point.position[1] * ih
      const isSite = point.type === 'site'
      const skip =
        (point.type === 'gate' &&
          (!state.gates || (iw < 1820 && Number(point.id.slice(4)) >= 4))) ||
        (point.type === 'minor' && iw < 1900) ||
        x < 0 ||
        x > w ||
        y < 0 ||
        y > h
      a.hidden = l.hidden = btn.hidden = skip
      if (skip) continue
      if (marker.sizeKey !== labelSizeKey) {
        marker.bw = btn.offsetWidth
        marker.bh = btn.offsetHeight
        marker.sizeKey = labelSizeKey
      }
      const { bw, bh } = marker
      const footprint = footprints[point.id]
      const rect = footprint || { x, y, w: 0, h: 0 }
      const midX = rect.x + rect.w / 2
      const midY = rect.y + rect.h / 2
      const gap = isSite ? (iw < 750 ? 5 : 10) : 6
      const above = [midX - bw / 2, rect.y - gap - bh]
      const below = [midX - bw / 2, rect.y + rect.h + gap]
      const before = [rect.x - gap - bw, midY - bh / 2]
      const after = [rect.x + rect.w + gap, midY - bh / 2]
      const lower = ['fairy', 'peach', 'camp'].includes(point.id) || point.name === '南门'
      const choices = lower ? [below, above, after, before] : [above, below, before, after]
      const primary = choices[0]
      choices.push(
        [rect.x - bw * 0.65, primary[1]],
        [rect.x + rect.w - bw * 0.35, primary[1]],
        [midX - bw / 2, above[1] - 19],
        [midX - bw / 2, below[1] + 19],
      )
      if (fit && w < 580 && isSite) {
        const [column, side] = narrowLabels[point.id]
        const row = side === 'top' ? Math.max(55, top + ih * 0.1 - bh) : top + ih * 0.81
        choices.unshift([w * column - bw / 2, row])
      }
      const origin = choices
        .map(([xx, yy]) => [clamp(xx, 4, w - bw - 4), yy])
        .find(([xx, yy]) => !collide(xx, yy, bw, bh))
      if (!origin) {
        btn.hidden = l.hidden = true
        a.hidden = isSite
        a.style.left = x + 'px'
        a.style.top = y + 'px'
        continue
      }
      const [bx, by] = origin
      occupied.push({ x: bx, y: by, w: bw, h: bh })
      btn.style.left = bx + 'px'
      btn.style.top = by + 'px'
      // Stop the leader at the silhouette. Running it to the ground anchor crosses the roof.
      const x1 = footprint ? clamp(bx + bw / 2, rect.x + rect.w * 0.14, rect.x + rect.w * 0.86) : x
      const y1 = footprint ? clamp(by + bh / 2, rect.y, rect.y + rect.h) : y
      const dx = clamp(x1, bx + 2, bx + bw - 2) - x1
      const dy = clamp(y1, by + 1, by + bh - 1) - y1
      a.style.left = l.style.left = x1 + 'px'
      a.style.top = l.style.top = y1 + 'px'
      a.hidden = isSite
      l.style.width = Math.hypot(dx, dy) + 'px'
      l.style.transform = 'rotate(' + Math.atan2(dy, dx) + 'rad)'
    }
  }
  function schedule() {
    if (!pendingFrame) pendingFrame = requestAnimationFrame(redraw)
  }
  function zone(name) {
    state.zone = name
    $('atlas').dataset.fit = String(name === 'all')
    if (name === 'all') {
      state.cx = state.cy = 0.5
      state.factor = 1
    } else {
      const { center, span, narrowSpan } = districts[name]
      const { w, base } = size()
      state.cx = center[0] / layout.width
      state.cy = center[1] / layout.height
      state.factor = ((w / base) * layout.width) / (w < 600 ? narrowSpan : span)
    }
    $('zones')
      .querySelectorAll('button')
      .forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.zone === name)))
    redraw()
  }
  function moved() {
    if (state.zone === '') return
    state.zone = ''
    $('atlas').dataset.fit = 'false'
    $('zones')
      .querySelectorAll('button')
      .forEach((b) => b.setAttribute('aria-pressed', 'false'))
  }
  function zoom(f, px = map.clientWidth / 2, py = map.clientHeight / 2) {
    const { w, h, iw, ih } = size(),
      ax = state.cx + (px - w / 2) / iw,
      ay = state.cy + (py - h / 2) / ih
    state.factor = clamp(state.factor * f, 1, 12)
    if (state.factor === 1) return zone('all')
    moved()
    const next = size()
    state.cx = ax - (px - next.w / 2) / next.iw
    state.cy = ay - (py - next.h / 2) / next.ih
    redraw()
  }
  $('zones').addEventListener('click', (e) => {
    const b = e.target.closest('[data-zone]')
    if (b) zone(b.dataset.zone)
  })
  $('plus').onclick = () => zoom(1.4)
  $('minus').onclick = () => zoom(1 / 1.4)
  $('fit').onclick = () => zone('all')
  $('gatesToggle').onclick = () => {
    state.gates = !state.gates
    $('gatesToggle').setAttribute('aria-pressed', String(state.gates))
    redraw()
  }
  $('overview').onclick = (e) => {
    const r = e.currentTarget.getBoundingClientRect()
    if (state.factor === 1) state.factor = 3
    state.cx = clamp((e.clientX - r.left) / r.width, 0, 1)
    state.cy = clamp((e.clientY - r.top) / r.height, 0, 1)
    moved()
    redraw()
  }
  map.addEventListener('dblclick', (e) => {
    if (e.target.closest('.pin')) return
    const r = map.getBoundingClientRect()
    zoom(1.8, e.clientX - r.left, e.clientY - r.top)
  })
  map.addEventListener('keydown', (e) => {
    if (!['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', '+', '=', '-', 'Home'].includes(e.key))
      return
    e.preventDefault()
    if (e.key === 'Home') return zone('all')
    if ('+=-'.includes(e.key)) return zoom(e.key === '-' ? 0.8 : 1.25)
    if (state.factor === 1) return
    const { iw, ih } = size()
    state.cx += (((e.key === 'ArrowRight') - (e.key === 'ArrowLeft')) * 75) / iw
    state.cy += (((e.key === 'ArrowDown') - (e.key === 'ArrowUp')) * 60) / ih
    moved()
    redraw()
  })
  map.addEventListener(
    'wheel',
    (e) => {
      if (!e.ctrlKey && !e.metaKey) return
      e.preventDefault()
      const r = map.getBoundingClientRect()
      zoom(Math.exp(-e.deltaY * 0.006), e.clientX - r.left, e.clientY - r.top)
    },
    { passive: false },
  )
  const fingers = new Map()
  let tap = null
  function buildingAt(clientX, clientY) {
    const { w, h, iw, ih } = size(),
      r = map.getBoundingClientRect()
    const x = ((clientX - r.left - w / 2 + state.cx * iw) * layout.width) / iw
    const y = ((clientY - r.top - h / 2 + state.cy * ih) * layout.height) / ih
    return scenes.find((s) => {
      if (!bounds[s.id]) return false
      const [left, top, width, height] = bounds[s.id]
      return x >= left && x <= left + width && y >= top && y <= top + height
    })
  }
  function center() {
    const v = [...fingers.values()]
    return v.reduce((a, p) => ({ x: a.x + p.x / v.length, y: a.y + p.y / v.length }), {
      x: 0,
      y: 0,
    })
  }
  function distance() {
    const [a, b] = [...fingers.values()]
    return Math.hypot(a.x - b.x, a.y - b.y)
  }
  let highlighted
  function highlight(id) {
    if (id === highlighted) return
    layer.querySelector('.highlighted')?.classList.remove('highlighted')
    highlighted = id
    if (id) layer.querySelector('[data-poi="' + id + '"]')?.classList.add('highlighted')
    map.classList.toggle('on-building', Boolean(id))
  }
  map.addEventListener('pointerleave', () => highlight(null))
  map.addEventListener('pointerdown', (e) => {
    if (e.button !== 0) return
    highlight(null)
    const pin = e.target.closest('.pin')
    tap = fingers.size ? null : { id: e.pointerId, x: e.clientX, y: e.clientY, pin }
    // Preserve native keyboard/click activation; transfer a drag off its label to the map.
    if (!pin) map.setPointerCapture(e.pointerId)
    fingers.set(e.pointerId, { x: e.clientX, y: e.clientY })
  })
  map.addEventListener('pointermove', (e) => {
    if (!fingers.has(e.pointerId)) {
      if (e.pointerType === 'mouse')
        highlight(e.target.closest('.pin')?.dataset.poi || buildingAt(e.clientX, e.clientY)?.id)
      return
    }
    if (tap && Math.hypot(e.clientX - tap.x, e.clientY - tap.y) > 6) {
      if (tap.pin) map.setPointerCapture(e.pointerId)
      tap = null
    }
    const prev = center(),
      before = fingers.size === 2 ? distance() : 0
    fingers.set(e.pointerId, { x: e.clientX, y: e.clientY })
    const now = center()
    if (before > 0) {
      const r = map.getBoundingClientRect()
      zoom(distance() / before, prev.x - r.left, prev.y - r.top)
    }
    if (state.factor === 1 || tap) return
    const { iw, ih } = size()
    state.cx -= (now.x - prev.x) / iw
    state.cy -= (now.y - prev.y) / ih
    if (Math.abs(now.x - prev.x) + Math.abs(now.y - prev.y) > 0) {
      moved()
      schedule()
    }
  })
  map.addEventListener('pointerup', (e) => {
    const hit = tap && !tap.pin && tap.id === e.pointerId && fingers.size === 1
    tap = null
    const scene = hit && buildingAt(e.clientX, e.clientY)
    if (scene) openPlace(scene)
  })
  map.addEventListener('pointercancel', () => {
    tap = null
  })
  for (const ev of ['pointercancel', 'pointerup'])
    map.addEventListener(ev, (e) => fingers.delete(e.pointerId))
  map.addEventListener('lostpointercapture', (e) => {
    if (e.target === map) fingers.delete(e.pointerId)
  })
  const reducedMotion = matchMedia('(prefers-reduced-motion: reduce)')
  function openPlace(s, replay = false) {
    if (dialog.open || pendingTransition) return
    const isScene = scenes.some((p) => p.id === s.id)
    beforeEntry = {
      state: { ...state },
      scroll: window.scrollY,
      focus: document.activeElement,
    }
    const previous = beforeEntry.state
    // A region-only landmark has no invented pin. Approach its documented district.
    const [x, y] = s.position || eastGate.position
    const duration = !isScene || reducedMotion.matches ? 0 : 440
    const endFactor = clamp(
      Math.max(previous.factor * 1.35, (map.clientHeight * 4.5) / map.clientWidth),
      1,
      12,
    )
    const start = performance.now()
    pendingTransition = s.id
    const token = ++transition
    if (isScene) {
      viewer.open(s)
      map.scrollIntoView({ block: 'nearest', behavior: 'instant' })
    }
    function tick(now) {
      if (transition !== token) return
      const t = duration ? Math.min(1, (now - start) / duration) : 1,
        ease = 1 - (1 - t) ** 3
      if (isScene) {
        state.factor = previous.factor + (endFactor - previous.factor) * ease
        state.cx = previous.cx + (x - previous.cx) * ease
        state.cy = previous.cy + (y - previous.cy) * ease
        redraw()
      }
      if (t < 1) {
        requestAnimationFrame(tick)
        return
      }
      pendingTransition = null
      $('detailTitle').textContent = s.name
      $('detailArea').textContent = s.area || (s.type === 'gate' ? '园区出入口' : '园区地标')
      $('detailText').textContent = s.text || ''
      $('detailWhere').textContent = s.where + (s.type === 'gate' ? ' 开放情况以现场为准。' : '')
      dialog.classList.toggle('landmark-only', !isScene)
      $('viewHeading').textContent = s.name
      dialog.showModal()
      document.body.classList.add('modal')
      scenePlan(scenes.includes(s) ? s : null)
      if (!replay) history.pushState({ ...history.state, wansuiView: s.id }, '')
    }
    tick(start)
  }
  function restoreMap() {
    viewer.close()
    if (beforeEntry) {
      Object.assign(state, beforeEntry.state)
      $('zones')
        .querySelectorAll('button')
        .forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.zone === state.zone)))
      redraw()
      window.scrollTo({ top: beforeEntry.scroll, behavior: 'instant' })
      beforeEntry.focus?.focus?.({ preventScroll: true })
      beforeEntry = null
    }
  }
  function leaveScene() {
    if (history.state?.wansuiView) {
      history.back()
      return
    }
    dialog.close()
  }
  $('leaveScene').onclick = leaveScene
  dialog.addEventListener('cancel', (e) => {
    e.preventDefault()
    leaveScene()
  })
  window.addEventListener('popstate', (e) => {
    if (pendingTransition) {
      transition++
      pendingTransition = null
      restoreMap()
    }
    if (dialog.open) {
      dialog.close()
    } else if (e.state?.wansuiView) {
      // A browser Forward action reopens the existing entry without adding another one.
      const s =
        points.find((p) => p.id === e.state.wansuiView) ||
        scenes.find((p) => p.id === e.state.wansuiView)
      if (s) openPlace(s, true)
    }
  })
  for (const s of scenes) {
    const b = elt('button', 'scene-card'),
      img = elt('img')
    img.src = atlasFile(s.id + '-thumb.webp')
    img.width = 400
    img.height = 226
    img.loading = 'lazy'
    img.alt = ''
    const line = elt('span', 'card-line')
    line.append(elt('b', '', s.name), elt('small', '', s.area))
    b.append(img, line)
    b.onclick = () => openPlace(s)
    $('cards').append(b)
  }
  $('sourceNotes').innerHTML =
    '<p>园区轮廓、出入口和七处景点的位置依照项目收录的全幅园区导览图转绘。飞仙桥以南的桃花林和西侧的桃花岛在图上各有标注。仙侠奇境以同名广场作为片区锚点。已与景区官网智慧地图交叉核对。</p><p>银丝古建的东门片区依据记者现场报道。导览图未标出具体楼栋，从东门片区可进入银丝古建细景。</p><p>底图采用斜俯视沙盘，园区水岸和城墙按导览图转绘，七处景观使用 Blender 原模型并适度放大，以便识别。图面方位可作游览参考，入口开放和步行通行情况以现场为准。</p><p><a href="https://resource.dasongwuxiacheng.com/file-bucket/4a9824c58c4a4a969e1fb8858792e595.png" target="_blank" rel="noopener">查看官网导览原图 ↗</a>　<a href="https://mall.dasongwuxiacheng.com/wxmall/index.html?m_code=dwr1Op9C3C5qVSng3ZWSFA&amp;maid=1#/?id=16493" target="_blank" rel="noopener">景区官方分区资料 ↗</a>　<a href="https://www.ctdsb.net/c1476_202512/2616701.html" target="_blank" rel="noopener">银丝古建现场报道 ↗</a></p>'
  $('sourcesOpen').onclick = () => {
    $('sources').showModal()
    document.body.classList.add('modal')
  }
  for (const b of document.querySelectorAll('[data-close]'))
    b.onclick = () => $(b.dataset.close).close()
  for (const d of document.querySelectorAll('dialog')) {
    d.addEventListener('close', () => {
      document.body.classList.remove('modal')
      if (d === dialog) {
        restoreMap()
      }
    })
    d.addEventListener('click', (e) => {
      if (e.target === d) {
        const r = d.getBoundingClientRect()
        if (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom)
          d === dialog ? leaveScene() : d.close()
      }
    })
  }
  const chrome = [
    ...document.querySelectorAll(
      '.titleblock, .zones, .map-tools, .north, .map-actions, .overview',
    ),
  ]
  new ResizeObserver(() => {
    if (state.zone && !pendingTransition && !dialog.open) zone(state.zone)
    else schedule()
  }).observe(map)
  // 「安排进行程」：沿用主站当前行程（同一浏览器、同一登录），只读写素材篮里的万岁山；
  // 没有行程或读不到时，引导去景区详情页加入（建行程、换设备接续都由主站负责）。
  // 节目按舞台列：places.js 里这处景观的 stages 与资料库场次的舞台名逐字对上才算，不按相近字词猜；
  // 资料只说明“哪天的节目单上在这里演过”，当天演不演以景区详情和现场公告为准。离线单文件没有接口，整块不显示。
  const WANSUI = 'place:pl_wb_000002'
  let stageList = null
  const dayText = (iso) => iso.slice(5).split('-').map(Number).join(' 月 ') + ' 日'
  function api(path, method = 'GET', body) {
    const owner = localStorage.getItem('bl-v2-test-owner')
    return fetch('/api/v2' + path, {
      method,
      credentials: 'same-origin',
      headers: { 'X-BL-CSRF': '1', ...(owner ? { 'X-BL-Owner': owner } : {}), ...(body ? { 'Content-Type': 'application/json' } : {}) },
      ...(body ? { body: JSON.stringify(body) } : {}),
    }).then((r) => (r.ok ? r.json() : Promise.reject(new Error(String(r.status)))))
  }
  function wansuiPriority(trip) {
    for (const group of Object.values(trip?.basket || {}))
      for (const [priority, items] of Object.entries(group || {}))
        if ((items || []).some((item) => item.item_id === WANSUI)) return priority
    return null
  }
  const PRIORITY_LABEL = { must: '必去', want: '想去', backup: '候补' }
  async function scenePlan(s) {
    const box = $('scenePlan')
    box.hidden = !s || location.protocol === 'file:'
    if (box.hidden) return
    const button = $('basketWansui'), elsewhere = $('basketElsewhere'), status = $('basketStatus')
    button.hidden = true
    elsewhere.hidden = true
    status.textContent = ''
    $('namedPrograms').hidden = true
    $('programsLink').href = '/item/' + WANSUI + '#v2-program-heading'
    const tripId = localStorage.getItem('bl-v2-trip')
    const trip = tripId ? await api('/trips/' + tripId).catch(() => null) : null
    if (!box.hidden && $('detailTitle').textContent === s.name) {
      const priority = trip && wansuiPriority(trip)
      if (priority) status.textContent = '万岁山已在素材篮（' + (PRIORITY_LABEL[priority] || priority) + '）。'
      else if (trip) {
        button.hidden = false
        button.disabled = false
        button.onclick = async () => {
          button.disabled = true
          status.textContent = '正在加入……'
          try {
            const latest = await api('/trips/' + tripId)
            const saved = wansuiPriority(latest) ||
              wansuiPriority(await api('/trips/' + tripId + '/basket/items/' + encodeURIComponent(WANSUI), 'PUT',
                { priority: 'want', expected_revision: latest.basket_revision }))
            button.hidden = true
            status.textContent = '已加入素材篮（' + (PRIORITY_LABEL[saved] || '想去') + '）。回到行程页就能安排。'
          } catch (e) {
            button.disabled = false
            status.textContent = '没加进去，请稍后再试，或去景区详情页加入。'
          }
        }
      } else elsewhere.hidden = false
    }
    if (!s.stages?.length) return
    try {
      stageList = stageList || (await api('/catalog/' + WANSUI + '/stages')).stages || []
    } catch (e) {
      stageList = null
      return
    }
    if ($('detailTitle').textContent !== s.name) return
    const mine = stageList.filter((stage) => s.stages.includes(stage.stage_name))
    const rows = new Map()
    for (const stage of mine)
      for (const program of stage.programs) {
        const row = rows.get(program.program_id) || { ...program, where: [] }
        row.where.push(stage.stage_name.replace(s.name + '·', ''))
        if (program.seen_on && !(row.seen_on >= program.seen_on)) row.seen_on = program.seen_on
        rows.set(program.program_id, row)
      }
    const list = [...rows.values()].sort((a, b) => a.name.localeCompare(b.name, 'zh'))
    if (!list.length) return
    $('namedTitle').textContent = '在' + s.name + '演过的节目'
    $('namedList').replaceChildren(...list.map((row) => {
      const li = document.createElement('li')
      const name = document.createElement(row.item_id ? 'a' : 'span')
      name.textContent = row.name
      if (row.item_id) name.href = '/item/' + row.item_id
      li.append(name)
      if (mine.length > 1) li.append('（' + row.where.join('、') + '）')
      return li
    }))
    const days = [...new Set(list.map((row) => row.seen_on).filter(Boolean))].sort()
    $('namedNote').textContent = (days.length
      ? '据景区 ' + dayText(days[0]) + (days.length > 1 ? '至 ' + dayText(days.at(-1)) : '') + ' 的节目单。'
      : '') + '哪天演、几点开演，以景区详情和现场公告为准。'
    $('namedPrograms').hidden = false
  }
  zone(state.zone)
  if (history.state?.wansuiView) {
    const place = [...points, ...scenes].find((p) => p.id === history.state.wansuiView)
    if (place) openPlace(place, true)
  }
})()
