window.createParkOrbit = function (asset) {
  const get = (id) => document.getElementById(id)
  const box = get('heroBox'),
    canvas = get('orbitCanvas'),
    photo = get('hero')
  const buttons = get('mediaTabs'),
    shots = get('photoTabs'),
    tools = get('cameraTools')
  const hint = get('angleHint'),
    notice = get('frameStatus')
  const shortMotion = matchMedia('(prefers-reduced-motion: reduce)')
  const touch = matchMedia('(pointer: coarse)')
  const rad = Math.PI / 180,
    clamp = (v, min, max) => Math.min(max, Math.max(min, v))
  // Targets are in the same metre-scale, Y-up coordinates as the original models.
  const layouts = {
    bridge: { at: [0, 6, 0], d: 66, labels: ['临水正面', '桥头纵览', '对岸回望', '俯看廊顶'] },
    street: { at: [0, 4, -4], d: 74, labels: ['沿河街面', '街口纵览', '街后立面', '街区鸟瞰'] },
    ship: { at: [0, 11, -1], d: 68, labels: ['全船侧舷', '船端纵览', '另一侧船舷', '甲板鸟瞰'] },
    fairy: { at: [0, 4, -3], d: 61, labels: ['水榭正面', '沿廊侧望', '水榭背面', '楼阁鸟瞰'] },
    stage: { at: [0, 8, -2], d: 70, labels: ['正面看台', '舞台侧翼', '后台斜望', '全场鸟瞰'] },
    peach: { at: [-3, 2, 0], d: 59, labels: ['林径正面', '侧看林岸', '对岸回望', '花林鸟瞰'] },
    camp: { at: [0, 2, 0], d: 71, labels: ['栈道正面', '侧看营地', '另一端营地', '花田鸟瞰'] },
    silver: { at: [0, 3, -1], d: 51, labels: ['沿街正面', '侧看楼阁', '街尾回望', '屋脊鸟瞰'] },
  }
  // Low front cameras place the visitor at the landmark; elevated presets show its full footprint.
  const entryCameras = {
    bridge: [-10, 8, [0, 6.2, 0], 55],
    street: [17, 8, [-2, 4.1, -5], 48],
    ship: [12, 10, [0, 11, -1], 68],
    fairy: [15, 7, [-1, 4.7, -6], 46],
    stage: [3, 12, [0, 8, -3], 67],
    peach: [-17, 5, [-7, 3.1, -2.5], 31],
    camp: [5, 12, [0, 2.4, -1], 52],
    silver: [3, 7, [-1.2, 3.8, 2], 35],
  }
  const frames = {
    front: [0, 18, 1],
    side: [90, 19, 0.92],
    back: [180, 23, 1],
    above: [297, 67, 1.12],
  }
  let place,
    layout,
    renderer,
    controller,
    pose,
    ready = false,
    failure = '',
    mode = 'orbit',
    preset = 'front',
    still = ''
  let scheduled = 0,
    tween = 0,
    interacting = false,
    endTimer = 0,
    photoToken = 0
  const pointers = new Map()
  function draw() {
    if (!scheduled)
      scheduled = requestAnimationFrame(() => {
        scheduled = 0
        if (ready && mode === 'orbit') renderer.draw(pose, interacting)
      })
  }
  function settling() {
    interacting = true
    clearTimeout(endTimer)
    endTimer = setTimeout(() => {
      if (!pointers.size) {
        interacting = false
        draw()
      }
    }, 140)
  }
  function stop() {
    cancelAnimationFrame(tween)
    tween = 0
  }
  function cancelGesture() {
    pointers.clear()
    interacting = false
    clearTimeout(endTimer)
  }
  function poseFor(key) {
    const aspect = (box.clientWidth || 825) / (box.clientHeight || 550)
    if (key === 'front') {
      const [yaw, pitch, at, distance] = entryCameras[place.id]
      return {
        yaw: yaw * rad,
        pitch: pitch * rad,
        at: [...at],
        distance: distance * Math.max(1, 1.42 / aspect),
      }
    }
    let [yaw, pitch, k] = frames[key]
    if (key === 'back') {
      yaw = place.id === 'stage' ? 135 : 166
      pitch = place.id === 'stage' ? 36 : 17
    }
    const next = { yaw: yaw * rad, pitch: pitch * rad, at: [...layout.at], distance: layout.d * k }
    return ready ? renderer.fit(next, aspect) : next
  }
  function imgURL(name) {
    if (name === 'original') return asset('orbit/' + place.id + '/original.webp')
    if (name === 'detail') return asset(place.id + '-detail.webp')
    if (name === 'night') return asset(place.id + '-b.webp')
    return asset('orbit/' + place.id + '/' + name + '.webp')
  }
  function setPhoto(name) {
    const token = ++photoToken
    const image = new Image()
    image.decoding = 'async'
    image.src = imgURL(name)
    image
      .decode()
      .then(() => {
        if (token !== photoToken || !place) return
        photo.src = image.src
        photo.alt =
          place.name +
          ' · ' +
          (layout.labels[Object.keys(frames).indexOf(name)] ||
            { original: '原作全景', night: '灯光定格', detail: '原作细部' }[name])
        photo.dataset.view = name
      })
      .catch(() => {})
  }
  function controls() {
    canvas.hidden = !(ready && mode === 'orbit')
    photo.hidden = !canvas.hidden
    tools.hidden = !ready || mode !== 'orbit'
    get('returnOrbit').hidden = mode === 'orbit'
    hint.hidden = !ready || mode !== 'orbit'
    box.classList.toggle('exploring', ready && mode === 'orbit')
    box.classList.toggle('photographic', mode === 'still')
    buttons
      .querySelectorAll('button')
      .forEach((b) =>
        b.setAttribute('aria-pressed', String(mode === 'orbit' && b.dataset.view === preset)),
      )
    shots
      .querySelectorAll('button')
      .forEach((b) =>
        b.setAttribute('aria-pressed', String(mode === 'still' && b.dataset.view === still)),
      )
    notice.hidden = mode !== 'orbit' || ready
    notice.textContent = failure ? '预渲染机位 · 重试三维' : '正在载入三维景观…'
    notice.disabled = !failure
    box.dataset.mode =
      mode === 'still' ? 'still' : ready ? 'orbit' : failure ? 'fallback' : 'loading'
  }
  function turn(key, smooth = true) {
    if (!place) return
    stop()
    cancelGesture()
    const visibleOrbit = mode === 'orbit' && ready
    mode = 'orbit'
    preset = key
    still = ''
    const target = poseFor(key)
    if (!ready) {
      setPhoto(key)
      pose = target
      controls()
      return
    }
    controls()
    if (!smooth || !visibleOrbit || shortMotion.matches) {
      pose = target
      draw()
      return
    }
    const from = { ...pose, at: [...pose.at] },
      start = performance.now()
    const delta = Math.atan2(Math.sin(target.yaw - from.yaw), Math.cos(target.yaw - from.yaw))
    function step(now) {
      const t = clamp((now - start) / 410, 0, 1),
        k = t * t * (3 - 2 * t)
      pose = {
        yaw: from.yaw + delta * k,
        pitch: from.pitch + (target.pitch - from.pitch) * k,
        distance: from.distance + (target.distance - from.distance) * k,
        at: from.at.map((a, i) => a + (target.at[i] - a) * k),
      }
      interacting = t < 1
      draw()
      if (t < 1) tween = requestAnimationFrame(step)
      else tween = 0
    }
    tween = requestAnimationFrame(step)
  }
  function original(key) {
    if (!place) return
    stop()
    cancelGesture()
    mode = 'still'
    still = key
    setPhoto(key)
    controls()
  }
  function resume() {
    if (!place) return
    mode = 'orbit'
    still = ''
    if (!ready) setPhoto(preset || 'front')
    controls()
    draw()
  }
  function change() {
    stop()
    if (preset) {
      preset = ''
      controls()
    }
    settling()
    draw()
  }
  function zoom(factor) {
    if (!ready || mode !== 'orbit') return
    pose.distance = clamp(pose.distance * factor, layout.d * 0.075, layout.d * 2.9)
    change()
  }
  function rotate(dx, dy) {
    pose.yaw -= (dx / Math.max(220, box.clientWidth)) * Math.PI * 1.65
    pose.pitch = clamp(
      pose.pitch + (dy / Math.max(140, box.clientHeight)) * Math.PI * 0.78,
      3 * rad,
      86 * rad,
    )
    change()
  }
  function pan(dx, dy) {
    const amount = (2 * pose.distance * Math.tan(19 * rad)) / Math.max(1, box.clientHeight)
    const { yaw, pitch } = pose,
      s = Math.sin,
      c = Math.cos
    const right = [c(yaw), 0, -s(yaw)],
      up = [-s(yaw) * s(pitch), c(pitch), -c(yaw) * s(pitch)]
    pose.at = pose.at.map((a, i) =>
      clamp(
        a + (-dx * right[i] + dy * up[i]) * amount,
        layout.at[i] - layout.d * 0.8,
        layout.at[i] + layout.d * 0.8,
      ),
    )
    change()
  }
  function centroid() {
    const v = [...pointers.values()]
    return {
      x: v.reduce((a, p) => a + p.x, 0) / v.length,
      y: v.reduce((a, p) => a + p.y, 0) / v.length,
      gap: v.length === 2 ? Math.hypot(v[1].x - v[0].x, v[1].y - v[0].y) : 0,
    }
  }
  box.addEventListener('pointerdown', (e) => {
    if (!ready || mode !== 'orbit' || e.target.closest('button') || e.button > 2) return
    stop()
    box.setPointerCapture(e.pointerId)
    pointers.set(e.pointerId, { x: e.clientX, y: e.clientY, pan: e.shiftKey || e.button !== 0 })
  })
  box.addEventListener('pointermove', (e) => {
    const p = pointers.get(e.pointerId)
    if (!p) return
    const prior = centroid()
    const dx = e.clientX - p.x,
      dy = e.clientY - p.y
    p.x = e.clientX
    p.y = e.clientY
    const now = centroid()
    if (pointers.size === 2) {
      if (prior.gap > 2 && now.gap > 2) zoom(prior.gap / now.gap)
      pan(now.x - prior.x, now.y - prior.y)
    } else if (dx || dy) {
      if (p.pan || e.shiftKey) pan(dx, dy)
      else rotate(dx, dy)
    }
  })
  for (const name of ['pointerup', 'pointercancel', 'lostpointercapture'])
    box.addEventListener(name, (e) => {
      if (pointers.delete(e.pointerId) && !pointers.size) {
        interacting = false
        draw()
      }
    })
  box.addEventListener('contextmenu', (e) => {
    if (mode === 'orbit' && ready) e.preventDefault()
  })
  box.addEventListener(
    'wheel',
    (e) => {
      if (!ready || mode !== 'orbit') return
      e.preventDefault()
      zoom(Math.exp(clamp(e.deltaY * (e.deltaMode === 1 ? 15 : 1), -160, 160) * 0.0022))
    },
    { passive: false },
  )
  box.addEventListener('keydown', (e) => {
    if (!ready || mode !== 'orbit' || e.target.closest('button')) return
    const k = e.key
    if (!['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', '+', '=', '-', 'Home'].includes(k))
      return
    e.preventDefault()
    if (k === 'Home') {
      turn('front')
      return
    }
    if (['+', '=', '-'].includes(k)) {
      zoom(k === '-' ? 1.25 : 0.8)
      return
    }
    const dx = Number(k === 'ArrowRight') - Number(k === 'ArrowLeft'),
      dy = Number(k === 'ArrowUp') - Number(k === 'ArrowDown')
    if (e.shiftKey) pan(dx * 24, dy * 20)
    else {
      pose.yaw += dx * 15 * rad
      pose.pitch = clamp(pose.pitch + dy * 9 * rad, 3 * rad, 86 * rad)
      change()
    }
  })
  get('zoomIn').onclick = () => zoom(0.78)
  get('zoomOut').onclick = () => zoom(1.28)
  get('homeCamera').onclick = () => turn('front')
  get('returnOrbit').onclick = resume
  function addButtons(container, entries, callback) {
    container.replaceChildren()
    for (const [key, label] of entries) {
      const b = document.createElement('button')
      b.type = 'button'
      b.textContent = label
      b.dataset.view = key
      b.onclick = () => callback(key)
      container.append(b)
    }
  }
  async function response(name, signal) {
    const r = await fetch(asset(name), { signal })
    if (!r.ok) throw Error('资源未载入')
    return r
  }
  async function mesh(name, signal) {
    const bytes = await (await response(name, signal)).arrayBuffer()
    const signature = new Uint8Array(bytes, 0, 2)
    if (signature[0] !== 31 || signature[1] !== 139) return bytes
    return new Response(
      new Blob([bytes]).stream().pipeThrough(new DecompressionStream('gzip')),
    ).arrayBuffer()
  }
  async function load() {
    controller?.abort()
    const current = new AbortController()
    controller = current
    const { signal } = current
    ready = false
    failure = ''
    controls()
    let bitmap, sky
    try {
      if (!renderer) renderer = window.createParkRenderer(canvas)
      const path = 'orbit/' + place.id,
        small = !renderer.highResolution || touch.matches || navigator.connection?.saveData
      const makeTexture = async (file) => {
        const blob = await (await response(path + '/' + file + '.webp', signal)).blob()
        let bitmap
        if (typeof createImageBitmap === 'function') {
          bitmap = await createImageBitmap(blob, {
            premultiplyAlpha: 'none',
            colorSpaceConversion: 'none',
          })
        } else {
          const url = URL.createObjectURL(blob)
          try {
            bitmap = new Image()
            bitmap.src = url
            await bitmap.decode()
          } finally {
            URL.revokeObjectURL(url)
          }
        }
        if (signal.aborted) {
          bitmap.close?.()
          throw new DOMException('Closed', 'AbortError')
        }
        return bitmap
      }
      const jobs = await Promise.allSettled([
        mesh(path + '.glb.gz', signal),
        response(path + '/views.json', signal).then((r) => r.json()),
        makeTexture(small ? 'surface-small' : 'surface'),
        makeTexture('horizon'),
      ])
      if (jobs[2].status === 'fulfilled') bitmap = jobs[2].value
      if (jobs[3].status === 'fulfilled') sky = jobs[3].value
      signal.throwIfAborted()
      for (const result of jobs) if (result.status === 'rejected') throw result.reason
      renderer.mount(jobs[0].value, jobs[1].value, bitmap, place.id, sky)
      ready = true
      pose = poseFor(preset || 'front')
      controls()
      draw()
    } catch (e) {
      if (!signal.aborted) {
        failure = String(e.message || e)
        controls()
      }
    } finally {
      bitmap?.close?.()
      sky?.close?.()
    }
  }
  notice.onclick = () => {
    if (place && failure) load()
  }
  canvas.addEventListener('webglcontextlost', (e) => {
    e.preventDefault()
    controller?.abort()
    renderer = null
    ready = false
    failure = '图形上下文中断'
    if (place) {
      setPhoto(preset || 'front')
      controls()
    }
  })
  canvas.addEventListener('webglcontextrestored', () => {
    if (place) load()
  })
  new ResizeObserver(() => {
    if (!place || !box.clientWidth) return
    if (ready && preset && !tween) pose = poseFor(preset)
    draw()
  }).observe(box)
  function close() {
    controller?.abort()
    controller = null
    cancelGesture()
    stop()
    cancelAnimationFrame(scheduled)
    scheduled = 0
    renderer?.clear()
    photoToken++
    ready = false
    failure = ''
    place = null
    photo.removeAttribute('src')
    delete photo.dataset.view
    canvas.hidden = true
  }
  function open(selected) {
    close()
    place = selected
    layout = layouts[place.id]
    pose = poseFor('front')
    mode = 'orbit'
    preset = 'front'
    still = ''
    hint.textContent = touch.matches
      ? '单指环绕 · 双指缩放或平移'
      : '拖动环绕 · 滚轮缩放 · Shift 拖动平移'
    addButtons(
      buttons,
      Object.keys(frames).map((key, i) => [key, layout.labels[i]]),
      turn,
    )
    addButtons(
      shots,
      [
        ['original', '原作全景'],
        ['detail', place.id === 'bridge' ? '檐角细部' : place.detail],
        ['night', place.id === 'stage' ? '青绿金月' : '灯光定格'],
      ],
      original,
    )
    photo.src = asset(place.id + '-thumb.webp')
    setPhoto('front')
    controls()
    load()
  }
  return { open, close }
}
