/* Perspective renderer for the locally exported glTF meshes and their Blender color/depth views. */
window.createParkRenderer = function (canvas) {
  const options = {
    alpha: true,
    antialias: true,
    premultipliedAlpha: false,
    powerPreference: 'low-power',
  }
  const gl = canvas.getContext('webgl2', options) || canvas.getContext('webgl', options)
  if (!gl || gl.getParameter(gl.MAX_TEXTURE_SIZE) < 2048) throw Error('当前设备使用预渲染机位')
  const modern =
    typeof WebGL2RenderingContext !== 'undefined' && gl instanceof WebGL2RenderingContext
  const uintIndices = modern || gl.getExtension('OES_element_index_uint')
  const head = modern ? '#version 300 es\n' : ''
  const input = modern ? 'in' : 'attribute',
    varying = modern ? 'out' : 'varying'
  const pixel = modern ? 'fragColor' : 'gl_FragColor'
  const vertex =
    head +
    `precision highp float;
    ${input} vec3 position,normal; ${input} vec4 color;
    uniform vec3 eye, right, up, outward;
    uniform vec2 focal; uniform vec2 clipZ; uniform float floorPass,mirrorPass,waterHeight;
    ${varying} vec3 world, surface, pigment;
    void main(){
      vec3 pos=position;
      if(mirrorPass>.5)pos.y=waterHeight*2.-pos.y;
      if(floorPass>1.5)pos.y=waterHeight;
      vec3 delta=pos-eye;
      float z=-dot(delta,outward);
      gl_Position=vec4(dot(delta,right)*focal.x,dot(delta,up)*focal.y,z*clipZ.x+clipZ.y,z);
      if(floorPass < -.5)gl_Position=vec4(position.xy,0.,1.);
      world=position; surface=normal; pigment=color.rgb;
    }`
  const fragment =
    head +
    `precision highp float;
    ${modern ? 'in' : 'varying'} vec3 world,surface,pigment;
    ${modern ? 'out vec4 fragColor;' : ''}
    uniform sampler2D photographs; uniform vec4 U[16], V[16], D[16], viewInfo[16];
    uniform sampler2D horizon;uniform vec3 right,up,outward;uniform vec2 focal;
    uniform sampler2D reflection;uniform vec2 viewport;uniform vec3 eye, floorCenter; uniform vec2 floorRadius; uniform float floorPass;
    void main(){
      if(floorPass < -.5){
        vec2 coord=gl_FragCoord.xy/viewport*2.-1.;
        vec3 ray=normalize(-outward + right*coord.x/focal.x+up*coord.y/focal.y);
        vec2 uv=vec2(.5+atan(ray.x,-ray.z)/6.2831853,.5-asin(clamp(ray.y,-1.,1.))/3.14159265);
        vec3 b=${modern ? 'texture' : 'texture2D'}(horizon,uv).rgb;
        vec3 studio=mix(vec3(.85,.88,.84),vec3(.97,.96,.91),1.-.28*dot(coord,coord));
        float landscape=(1.-smoothstep(.15,.32,outward.y))*smoothstep(-.47,-.14,ray.y);
        ${pixel}=vec4(mix(studio,b,landscape),1.);return;
      }
      if(floorPass>0.5){
        vec2 p=(world.xz-floorCenter.xz)/floorRadius;
        if(floorPass>1.5){
          float r=length(p)/mix(2.95,1.,smoothstep(.15,.38,outward.y));
          if(r>1.)discard;
          vec2 q=world.xz;
          float w1=sin(q.y*4.7+q.x*.64+1.5*sin(q.x*.71));
          float w2=sin(q.y*8.4-q.x*.85+sin(q.y*.6+q.x*.4));
          float w3=sin(q.x*2.2+q.y*2.35);
          vec2 uv=gl_FragCoord.xy/viewport;
          vec4 reflected=${modern ? 'texture' : 'texture2D'}(reflection,clamp(uv+vec2(w1+w2*.4,w2+w3*.4)*.0014,.001,.999));
          vec3 water=mix(vec3(.16,.29,.34),vec3(.48,.60,.55),.18+.36*r*r+.047*w1+.021*w2);
          water+=vec3(.065,.072,.062)*pow(max(0.,(w1+w2*.45+w3*.15)/1.6),7.);
          water=mix(water,reflected.rgb*vec3(.84,.97,.98),reflected.a*.53);
          water=mix(water,vec3(.67,.73,.66),smoothstep(.97,1.,r)*.55);
          ${pixel}=vec4(water,1.);return;
        }
        float a=.25*exp(-2.5*dot(p,p));
        ${pixel}=vec4(.20,.24,.23,a); return;
      }
      vec3 N=normalize(surface);
      if(dot(N,eye-world)<0.) N=-N;
      float sky=.80+.20*N.y;
      vec3 fallback=pow(clamp(pigment,0.,1.),vec3(1./2.2))*
        (sky+.18*max(0.,dot(N,normalize(vec3(-.45,.8,.4)))));
      vec4 point=vec4(world,1.); vec3 sum=vec3(0.); float weight=0.;
      for(int i=0;i<16;i++){
        float facing=dot(N,D[i].xyz);
        if(facing<.06)continue;
        vec2 uv=vec2(dot(U[i],point),dot(V[i],point));
        if(min(min(uv.x,1.-uv.x),min(uv.y,1.-uv.y))<.002)continue;
        vec2 cell=vec2(mod(float(i),4.),floor(float(i)/4.));
        vec4 sampleColor=${modern ? 'texture' : 'texture2D'}(photographs,(uv+cell)*.25);
        if(sampleColor.a<.075)continue;
        // Reject a sampled pixel if another part of the building hid this point in that render.
        float depth=((sampleColor.a*255.-24.)/230.)*viewInfo[i].y+viewInfo[i].x;
        float error=abs(depth+dot(D[i],point));
        float tolerance=.17+viewInfo[i].y*.008;
        float confidence=1.-smoothstep(tolerance,tolerance*3.4,error);
        float w=confidence*facing*facing*facing*viewInfo[i].z;
        sum+=sampleColor.rgb*w; weight+=w;
      }
      vec3 result=mix(fallback,sum/max(weight,.0001),smoothstep(.008,.17,weight));
      ${pixel}=vec4(clamp(result,0.,1.),1.);
    }`
  let program = gl.createProgram()
  const shaders = []
  function compile(type, source) {
    const s = gl.createShader(type)
    shaders.push(s)
    gl.shaderSource(s, source)
    gl.compileShader(s)
    if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw Error(gl.getShaderInfoLog(s))
    gl.attachShader(program, s)
  }
  try {
    compile(gl.VERTEX_SHADER, vertex)
    compile(gl.FRAGMENT_SHADER, fragment)
    gl.linkProgram(program)
    if (!gl.getProgramParameter(program, gl.LINK_STATUS)) throw Error(gl.getProgramInfoLog(program))
  } catch (e) {
    gl.deleteProgram(program)
    throw e
  } finally {
    shaders.forEach((s) => gl.deleteShader(s))
  }
  gl.useProgram(program)
  const uniforms = Object.fromEntries(
    [
      'eye',
      'right',
      'up',
      'outward',
      'focal',
      'clipZ',
      'floorPass',
      'floorCenter',
      'floorRadius',
      'photographs',
      'U[0]',
      'V[0]',
      'D[0]',
      'viewInfo[0]',
      'mirrorPass',
      'waterHeight',
      'reflection',
      'horizon',
      'viewport',
    ].map((k) => [k, gl.getUniformLocation(program, k)]),
  )
  const attrs = Object.fromEntries(
    ['position', 'normal', 'color'].map((k) => [k, gl.getAttribLocation(program, k)]),
  )
  const resources = []
  let texture, horizon, quad, floor, dimensions, vertexBindings, elements, support, pond, mirror
  function buffer(target, bytes) {
    const b = gl.createBuffer()
    resources.push(b)
    gl.bindBuffer(target, b)
    gl.bufferData(target, bytes, gl.STATIC_DRAW)
    return b
  }
  function clear() {
    while (resources.length) gl.deleteBuffer(resources.pop())
    if (texture) gl.deleteTexture(texture)
    if (horizon) gl.deleteTexture(horizon)
    horizon = null
    if (mirror) {
      gl.deleteTexture(mirror.color)
      gl.deleteRenderbuffer(mirror.depth)
      gl.deleteFramebuffer(mirror.fbo)
    }
    texture = null
    dimensions = null
    vertexBindings = null
    elements = null
    support = null
    mirror = null
  }
  function mount(bytes, views, bitmap, id, sky) {
    clear()
    try {
      const dv = new DataView(bytes)
      if (dv.getUint32(0, true) !== 0x46546c67) throw Error('模型文件未完整载入')
      const length = dv.getUint32(12, true),
        base = 28 + length
      const doc = JSON.parse(new TextDecoder().decode(new Uint8Array(bytes, 20, length)))
      const primitive = doc.meshes[0].primitives[0]
      const upload = (id, target) => {
        const a = doc.accessors[id],
          v = doc.bufferViews[a.bufferView]
        return {
          data: buffer(target, new Uint8Array(bytes, base + (v.byteOffset || 0), v.byteLength)),
          a,
          stride: v.byteStride || 0,
        }
      }
      vertexBindings = Object.entries({
        position: 'POSITION',
        normal: 'NORMAL',
        color: 'COLOR_0',
      }).map(([name, semantic]) => [
        attrs[name],
        upload(primitive.attributes[semantic], gl.ARRAY_BUFFER),
        semantic === 'COLOR_0' ? 4 : 3,
      ])
      elements = upload(primitive.indices, gl.ELEMENT_ARRAY_BUFFER)
      if (elements.a.componentType === gl.UNSIGNED_INT && !uintIndices)
        throw Error('当前设备使用预渲染机位')
      const position = vertexBindings[0][1].a
      dimensions = { min: position.min, max: position.max }
      const pv = doc.bufferViews[position.bufferView]
      const raw = new Float32Array(
        bytes,
        base + (pv.byteOffset || 0) + (position.byteOffset || 0),
        position.count * 3,
      )
      const step = Math.max(1, Math.floor(position.count / 12000))
      support = []
      for (let i = 0; i < position.count; i += step)
        support.push([raw[i * 3], raw[i * 3 + 1], raw[i * 3 + 2]])
      pond = id === 'bridge' || id === 'ship'
      gl.uniform1f(uniforms.waterHeight, id === 'ship' ? 0.55 : 0.04)
      if (pond) {
        mirror = {
          fbo: gl.createFramebuffer(),
          color: gl.createTexture(),
          depth: gl.createRenderbuffer(),
          w: 0,
          h: 0,
        }
        gl.activeTexture(gl.TEXTURE1)
        gl.bindTexture(gl.TEXTURE_2D, mirror.color)
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR)
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR)
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE)
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE)
      }
      const [x, y, z] = position.min.map((a, i) => (a + position.max[i]) / 2)
      const rx = (position.max[0] - position.min[0]) * (pond ? 0.62 : 0.6),
        rz = (position.max[2] - position.min[2]) * (id === 'ship' ? 1.05 : 0.6)
      const ground = position.min[1] - 0.16
      floor = buffer(
        gl.ARRAY_BUFFER,
        new Float32Array(
          [-4, -4, 4, -4, -4, 4, 4, 4].reduce(
            (vs, n, i, xy) =>
              i % 2 === 0 ? vs.concat(x + n * rx, ground, z + xy[i + 1] * rz) : vs,
            [],
          ),
        ),
      )
      gl.uniform3f(uniforms.floorCenter, x, y, z)
      gl.uniform2f(uniforms.floorRadius, rx, rz)
      const values = [[], [], [], []],
        dot = (a, b) => a.reduce((s, n, i) => s + n * b[i], 0)
      for (const v of views) {
        values[0].push(...v.right.map((a) => a / v.width), 0.5 - dot(v.right, v.center) / v.width)
        values[1].push(...v.up.map((a) => -a / v.width), 0.5 + dot(v.up, v.center) / v.width)
        values[2].push(...v.dir, -dot(v.dir, v.center))
        values[3].push(v.near, v.span, Math.min(5, 65 / v.width) ** 1.6, 0)
      }
      ;['U[0]', 'V[0]', 'D[0]', 'viewInfo[0]'].forEach((name, i) =>
        gl.uniform4fv(uniforms[name], new Float32Array(values[i])),
      )
      texture = gl.createTexture()
      gl.activeTexture(gl.TEXTURE0)
      gl.bindTexture(gl.TEXTURE_2D, texture)
      gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, false)
      gl.pixelStorei(gl.UNPACK_COLORSPACE_CONVERSION_WEBGL, gl.NONE)
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE)
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE)
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR)
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR)
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, bitmap)
      horizon = gl.createTexture()
      gl.activeTexture(gl.TEXTURE2)
      gl.bindTexture(gl.TEXTURE_2D, horizon)
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.REPEAT)
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE)
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR)
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR)
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, sky)
      gl.uniform1i(uniforms.horizon, 2)
      gl.activeTexture(gl.TEXTURE0)
      quad = buffer(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 0, 1, -1, 0, -1, 1, 0, 1, 1, 0]))
      gl.uniform1i(uniforms.photographs, 0)
      gl.uniform1i(uniforms.reflection, 1)
      if (gl.getError() === gl.OUT_OF_MEMORY) throw Error('当前设备使用预渲染机位')
    } catch (e) {
      clear()
      throw e
    }
  }
  function fit(pose, aspect) {
    if (!support) return pose
    const sa = Math.sin(pose.yaw),
      ca = Math.cos(pose.yaw),
      sb = Math.sin(pose.pitch),
      cb = Math.cos(pose.pitch)
    const right = [ca, 0, -sa],
      up = [-sa * sb, cb, -ca * sb],
      out = [sa * cb, sb, ca * cb]
    const tanV = Math.tan((19 * Math.PI) / 180),
      tanH = tanV * aspect
    // Fit the projected mesh in perspective, including the geometry nearest the camera.
    const projected = support.map((p) => {
      const x = p[0] - pose.at[0],
        y = p[1] - pose.at[1],
        z = p[2] - pose.at[2]
      return [
        x * right[0] + z * right[2],
        x * up[0] + y * up[1] + z * up[2],
        x * out[0] + y * out[1] + z * out[2],
      ]
    })
    let dx = 0,
      dy = 0,
      distance
    for (let pass = 0; pass < 3; pass++) {
      distance = 5
      let left = Infinity,
        rightEdge = -Infinity,
        bottom = Infinity,
        top = -Infinity
      for (const [x, y, z] of projected) {
        distance = Math.max(
          distance,
          z + Math.max(Math.abs(x - dx) / (0.9 * tanH), Math.abs(y - dy) / (0.82 * tanV)),
        )
      }
      if (pass === 2) break
      for (const [x, y, z] of projected) {
        const r = distance / (distance - z)
        left = Math.min(left, (x - dx) * r)
        rightEdge = Math.max(rightEdge, (x - dx) * r)
        bottom = Math.min(bottom, (y - dy) * r)
        top = Math.max(top, (y - dy) * r)
      }
      dx += (left + rightEdge) * 0.4
      dy += (bottom + top) * 0.4
    }
    return { ...pose, distance, at: pose.at.map((v, i) => v + dx * right[i] + dy * up[i]) }
  }
  function drawMesh() {
    gl.uniform1f(uniforms.floorPass, 0)
    for (const [loc, b, count] of vertexBindings) {
      gl.bindBuffer(gl.ARRAY_BUFFER, b.data)
      gl.enableVertexAttribArray(loc)
      gl.vertexAttribPointer(
        loc,
        count,
        b.a.componentType,
        !!b.a.normalized,
        b.stride,
        b.a.byteOffset || 0,
      )
    }
    gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, elements.data)
    gl.drawElements(
      gl.TRIANGLES,
      elements.a.count,
      elements.a.componentType,
      elements.a.byteOffset || 0,
    )
  }
  function drawFloor(pass) {
    for (const loc of Object.values(attrs)) gl.disableVertexAttribArray(loc)
    gl.bindBuffer(gl.ARRAY_BUFFER, pass < 0 ? quad : floor)
    gl.enableVertexAttribArray(attrs.position)
    gl.vertexAttribPointer(attrs.position, 3, gl.FLOAT, false, 0, 0)
    gl.uniform1f(uniforms.floorPass, pass)
    gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4)
  }
  function draw(pose, active) {
    if (!dimensions) return
    const w = canvas.clientWidth,
      h = canvas.clientHeight
    if (!w || !h) return
    const dpr = Math.min(devicePixelRatio || 1, active ? 1 : 1.65, (active ? 940 : 1600) / w)
    const width = Math.max(1, Math.round(w * dpr)),
      height = Math.max(1, Math.round(h * dpr))
    if (canvas.width !== width || canvas.height !== height) {
      canvas.width = width
      canvas.height = height
    }
    gl.viewport(0, 0, width, height)
    gl.clearColor(0, 0, 0, 0)
    gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT)
    const yaw = pose.yaw,
      pitch = pose.pitch,
      co = Math.cos,
      si = Math.sin
    const outward = [si(yaw) * co(pitch), si(pitch), co(yaw) * co(pitch)]
    const right = [co(yaw), 0, -si(yaw)],
      up = [-si(yaw) * si(pitch), co(pitch), -co(yaw) * si(pitch)]
    const eye = pose.at.map((p, i) => p + outward[i] * pose.distance)
    gl.uniform3fv(uniforms.eye, eye)
    gl.uniform3fv(uniforms.right, right)
    gl.uniform3fv(uniforms.up, up)
    gl.uniform3fv(uniforms.outward, outward)
    const f = 1 / Math.tan((Math.PI * 38) / 360)
    gl.uniform2f(uniforms.focal, (f * h) / w, f)
    gl.uniform2f(uniforms.clipZ, 1.0004, -0.20004)
    gl.disable(gl.CULL_FACE)
    gl.disable(gl.BLEND)
    gl.enable(gl.DEPTH_TEST)
    if (pond) {
      const mw = Math.min(active ? 320 : 520, width),
        mh = Math.max(1, Math.round((mw * height) / width))
      gl.activeTexture(gl.TEXTURE1)
      if (mirror.w !== mw || mirror.h !== mh) {
        gl.bindTexture(gl.TEXTURE_2D, mirror.color)
        gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, mw, mh, 0, gl.RGBA, gl.UNSIGNED_BYTE, null)
        gl.bindRenderbuffer(gl.RENDERBUFFER, mirror.depth)
        gl.renderbufferStorage(gl.RENDERBUFFER, gl.DEPTH_COMPONENT16, mw, mh)
        gl.bindFramebuffer(gl.FRAMEBUFFER, mirror.fbo)
        gl.framebufferTexture2D(
          gl.FRAMEBUFFER,
          gl.COLOR_ATTACHMENT0,
          gl.TEXTURE_2D,
          mirror.color,
          0,
        )
        gl.framebufferRenderbuffer(
          gl.FRAMEBUFFER,
          gl.DEPTH_ATTACHMENT,
          gl.RENDERBUFFER,
          mirror.depth,
        )
        mirror.w = mw
        mirror.h = mh
      } else gl.bindFramebuffer(gl.FRAMEBUFFER, mirror.fbo)
      // Sampling the active render target is invalid, even in a conditional shader branch.
      gl.bindTexture(gl.TEXTURE_2D, null)
      gl.viewport(0, 0, mw, mh)
      gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT)
      gl.uniform1f(uniforms.mirrorPass, 1)
      drawMesh()
      gl.bindFramebuffer(gl.FRAMEBUFFER, null)
      gl.bindTexture(gl.TEXTURE_2D, mirror.color)
      gl.activeTexture(gl.TEXTURE0)
      gl.viewport(0, 0, width, height)
    }
    gl.uniform1f(uniforms.mirrorPass, 0)
    gl.uniform2f(uniforms.viewport, width, height)
    gl.disable(gl.DEPTH_TEST)
    drawFloor(-1)
    gl.enable(gl.BLEND)
    gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA)
    drawFloor(1)
    gl.disable(gl.BLEND)
    gl.enable(gl.DEPTH_TEST)
    if (pond) drawFloor(2)
    drawMesh()
  }
  return { mount, draw, fit, clear, highResolution: gl.getParameter(gl.MAX_TEXTURE_SIZE) >= 4096 }
}
