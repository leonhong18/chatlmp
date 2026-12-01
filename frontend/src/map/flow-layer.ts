// Animated power flow: comet-shaped particles travelling along each energized branch, drawn in one
// instanced WebGL call. Direction follows the sign of the MW flow; screen speed grows with |MW|.
//
// Each particle is an instance {start, end, phase, rate, intensity}. Its position along the branch is
// fract(phase + rate · τ), where τ = ∫ dt / worldSizePx is integrated on the CPU every frame. That keeps
// the on-screen speed constant across zoom levels without the particles jumping when the zoom changes.
//
// Particles are spaced in screen pixels, not per segment: the instance set is rebuilt for the current zoom
// and the viewport (plus a margin) whenever the camera settles somewhere new, and capped at MAX_PARTICLES.
// A segment shorter than the spacing carries a particle with probability length / spacing, so a 15k-branch
// case at overview zoom draws a few thousand particles instead of one per segment.
import { MercatorCoordinate, type CustomLayerInterface, type Map as MLMap } from 'maplibre-gl'
import { hexToRgb } from '../themes/themes'

const VERT = `#version 300 es
precision highp float;
uniform mat4 u_matrix;
uniform vec2 u_viewport;
uniform float u_tau;
uniform float u_len_px;
uniform float u_width_px;
in vec2 a_corner;        // quad corner: x in [-1, 0] along the tail, y in [-1, 1] across
in vec2 a_start;
in vec2 a_end;
in float a_phase;
in float a_rate;         // signed: px per unit-τ divided by branch length (mercator)
in float a_intensity;
out vec2 v_uv;
out float v_intensity;
void main() {
  float t = fract(a_phase + abs(a_rate) * u_tau);
  vec2 from = a_rate < 0.0 ? a_end : a_start;
  vec2 to = a_rate < 0.0 ? a_start : a_end;
  vec2 p = mix(from, to, t);
  vec4 c0 = u_matrix * vec4(from, 0.0, 1.0);
  vec4 c1 = u_matrix * vec4(to, 0.0, 1.0);
  vec4 cp = u_matrix * vec4(p, 0.0, 1.0);
  vec2 s0 = c0.xy / c0.w * u_viewport * 0.5;
  vec2 s1 = c1.xy / c1.w * u_viewport * 0.5;
  vec2 dir = s1 - s0;
  float L = length(dir);
  dir = L > 1e-4 ? dir / L : vec2(1.0, 0.0);
  vec2 nrm = vec2(-dir.y, dir.x);
  float len = min(u_len_px * (0.55 + 0.45 * a_intensity), L * 0.45);
  vec2 off = dir * a_corner.x * len + nrm * a_corner.y * u_width_px * (0.75 + 0.5 * a_intensity) * 0.5;
  vec2 ndc = cp.xy / cp.w + off / (u_viewport * 0.5);
  gl_Position = vec4(ndc, 0.0, 1.0);
  v_uv = a_corner;
  // fade in/out at the branch ends so particles do not pop
  float edge = smoothstep(0.0, 0.06, t) * smoothstep(1.0, 0.94, t);
  v_intensity = a_intensity * edge;
}`

const FRAG = `#version 300 es
precision highp float;
uniform vec3 u_color;
uniform float u_alpha;
in vec2 v_uv;
in float v_intensity;
out vec4 frag;
void main() {
  float head = 1.0 + v_uv.x;            // 0 at tail end, 1 at the head
  float across = 1.0 - abs(v_uv.y);
  float a = pow(head, 1.6) * smoothstep(0.0, 0.7, across);
  a *= u_alpha * (0.35 + 0.65 * v_intensity);
  frag = vec4(u_color * a, a);           // premultiplied
}`

export interface FlowData {
  starts: ArrayLike<number> // mercator x,y per segment
  ends: ArrayLike<number>
  mw: ArrayLike<number> // signed MW per segment (from→to positive); NaN or 0 = no flow
  scale: number // MW at which particles reach full speed/intensity
}

const SPACING_PX = 20 // one particle per this many screen pixels of branch
const MAX_PARTICLES = 12000
const STRIDE = 8 // floats per instance

function compile(gl: WebGL2RenderingContext, type: number, src: string) {
  const s = gl.createShader(type)!
  gl.shaderSource(s, src)
  gl.compileShader(s)
  if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(s) || 'shader')
  return s
}

export class FlowLayer implements CustomLayerInterface {
  id = 'flow'
  type = 'custom' as const
  renderingMode = '2d' as const
  private map?: MLMap
  private gl?: WebGL2RenderingContext
  private prog?: WebGLProgram
  private vao?: WebGLVertexArrayObject
  private corners?: WebGLBuffer
  private inst?: WebGLBuffer
  private count = 0
  private tau = 0
  private last = 0
  private loc: Record<string, WebGLUniformLocation | null> = {}
  private data: FlowData | null = null
  private dirty = false
  private buf = new Float32Array(0) // instance data, reused across rebuilds
  private built: { zoom: number; w: number; s: number; e: number; n: number } | null = null
  private onMove = () => { if (this.data && this.stale()) { this.dirty = true; this.map?.triggerRepaint() } }
  color: [number, number, number] = [1, 1, 1]
  alpha = 0.9
  running = true
  visible = true

  setColor(hex: string, alpha: number) {
    this.color = hexToRgb(hex)
    this.alpha = alpha
    this.map?.triggerRepaint()
  }

  setData(d: FlowData) {
    this.data = d
    this.dirty = true
    this.map?.triggerRepaint()
  }

  onAdd(map: MLMap, gl: WebGL2RenderingContext) {
    this.map = map
    this.gl = gl
    const p = gl.createProgram()!
    gl.attachShader(p, compile(gl, gl.VERTEX_SHADER, VERT))
    gl.attachShader(p, compile(gl, gl.FRAGMENT_SHADER, FRAG))
    gl.linkProgram(p)
    if (!gl.getProgramParameter(p, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(p) || 'link')
    this.prog = p
    for (const u of ['u_matrix', 'u_viewport', 'u_tau', 'u_len_px', 'u_width_px', 'u_color', 'u_alpha']) this.loc[u] = gl.getUniformLocation(p, u)
    this.vao = gl.createVertexArray()!
    gl.bindVertexArray(this.vao)
    const corners = new Float32Array([-1, -1, 0, -1, 0, 1, -1, -1, 0, 1, -1, 1])
    const cb = this.corners = gl.createBuffer()!
    gl.bindBuffer(gl.ARRAY_BUFFER, cb)
    gl.bufferData(gl.ARRAY_BUFFER, corners, gl.STATIC_DRAW)
    const aCorner = gl.getAttribLocation(p, 'a_corner')
    gl.enableVertexAttribArray(aCorner)
    gl.vertexAttribPointer(aCorner, 2, gl.FLOAT, false, 0, 0)
    this.inst = gl.createBuffer()!
    gl.bindBuffer(gl.ARRAY_BUFFER, this.inst)
    const stride = 8 * 4
    const attr = (name: string, size: number, offset: number) => {
      const l = gl.getAttribLocation(p, name)
      gl.enableVertexAttribArray(l)
      gl.vertexAttribPointer(l, size, gl.FLOAT, false, stride, offset * 4)
      gl.vertexAttribDivisor(l, 1)
    }
    attr('a_start', 2, 0)
    attr('a_end', 2, 2)
    attr('a_phase', 1, 4)
    attr('a_rate', 1, 5)
    attr('a_intensity', 1, 6)
    gl.bindVertexArray(null)
    this.dirty = !!this.data
    map.on('moveend', this.onMove)
  }

  // The uploaded set no longer fits the camera: the zoom moved by more than ~1.3× or the view left the margin.
  private stale(): boolean {
    const b = this.built
    if (!b || !this.map) return true
    if (Math.abs(this.map.getZoom() - b.zoom) > 0.4) return true
    const v = this.map.getBounds()
    const [w, n] = toMercator(v.getWest(), v.getNorth())
    const [e, s] = toMercator(v.getEast(), v.getSouth())
    return w < b.w || e > b.e || n < b.n || s > b.s
  }

  private upload() {
    const gl = this.gl!
    const d = this.data!
    const map = this.map!
    const zoom = map.getZoom()
    // the viewport in mercator, grown by half its size on every side
    const v = map.getBounds()
    const [w0, n0] = toMercator(v.getWest(), v.getNorth())
    const [e0, s0] = toMercator(v.getEast(), v.getSouth())
    const mx = (e0 - w0) / 2, my = (s0 - n0) / 2
    const w = w0 - mx, e = e0 + mx, n = n0 - my, s = s0 + my
    const inView = (k: number) => {
      const x0 = d.starts[2 * k], y0 = d.starts[2 * k + 1], x1 = d.ends[2 * k], y1 = d.ends[2 * k + 1]
      return Math.max(x0, x1) >= w && Math.min(x0, x1) <= e && Math.max(y0, y1) >= n && Math.min(y0, y1) <= s
    }
    const live = (mw: number) => isFinite(mw) && Math.abs(mw) >= 0.5
    const n_ = d.mw.length
    // spacing in mercator units at this zoom, widened when the visible network would exceed the cap
    let spacing = SPACING_PX / (512 * Math.pow(2, zoom))
    let total = 0
    for (let k = 0; k < n_; k++) {
      if (!live(d.mw[k]) || !inView(k)) continue
      total += Math.hypot(d.ends[2 * k] - d.starts[2 * k], d.ends[2 * k + 1] - d.starts[2 * k + 1])
    }
    if (total / spacing > MAX_PARTICLES) spacing = total / MAX_PARTICLES
    if (this.buf.length < (MAX_PARTICLES + n_) * STRIDE) this.buf = new Float32Array((MAX_PARTICLES + n_) * STRIDE)
    const out = this.buf
    let c = 0
    for (let k = 0; k < n_; k++) {
      const mw = d.mw[k]
      if (!live(mw) || !inView(k)) continue
      const x0 = d.starts[2 * k], y0 = d.starts[2 * k + 1], x1 = d.ends[2 * k], y1 = d.ends[2 * k + 1]
      const len = Math.hypot(x1 - x0, y1 - y0)
      if (len <= 0) continue
      const jitter = (k * 0.618034) % 1
      // floor(len / spacing + jitter): a short segment carries a particle with probability len / spacing
      const count = Math.min(40, Math.floor(len / spacing + jitter))
      if (!count) continue
      const mag = Math.min(Math.abs(mw) / d.scale, 1)
      const speedPx = 10 + 70 * Math.pow(mag, 0.6) // screen px per second
      const rate = (Math.sign(mw) * speedPx) / len
      const intensity = 0.25 + 0.75 * Math.pow(mag, 0.5)
      for (let i = 0; i < count; i++, c += STRIDE) {
        out[c] = x0; out[c + 1] = y0; out[c + 2] = x1; out[c + 3] = y1
        out[c + 4] = (i / count + jitter) % 1; out[c + 5] = rate; out[c + 6] = intensity; out[c + 7] = 0
      }
    }
    gl.bindBuffer(gl.ARRAY_BUFFER, this.inst!)
    gl.bufferData(gl.ARRAY_BUFFER, out.subarray(0, c), gl.DYNAMIC_DRAW)
    this.count = c / STRIDE
    this.built = { zoom, w, s, e, n }
    this.dirty = false
  }

  render(gl: WebGL2RenderingContext, options: any) {
    if (this.dirty && this.data && this.prog) this.upload()
    if (!this.prog || !this.count || !this.visible) return
    const now = performance.now()
    const dt = this.last ? Math.min((now - this.last) / 1000, 0.1) : 0
    this.last = now
    const map = this.map!
    const worldPx = 512 * Math.pow(2, map.getZoom())
    if (this.running) this.tau += dt / worldPx
    gl.useProgram(this.prog)
    gl.uniformMatrix4fv(this.loc.u_matrix, false, options.defaultProjectionData.mainMatrix)
    gl.uniform2f(this.loc.u_viewport, gl.drawingBufferWidth, gl.drawingBufferHeight)
    gl.uniform1f(this.loc.u_tau, this.tau)
    const z = map.getZoom()
    const dpr = window.devicePixelRatio || 1
    gl.uniform1f(this.loc.u_len_px, (z < 6 ? 7 : z < 9 ? 10 : 14) * dpr)
    gl.uniform1f(this.loc.u_width_px, (z < 6 ? 2.0 : z < 9 ? 2.6 : 3.4) * dpr)
    gl.uniform3fv(this.loc.u_color, this.color)
    gl.uniform1f(this.loc.u_alpha, this.alpha)
    gl.bindVertexArray(this.vao!)
    gl.enable(gl.BLEND)
    gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA)
    gl.drawArraysInstanced(gl.TRIANGLES, 0, 6, this.count)
    gl.bindVertexArray(null)
    if (this.running) map.triggerRepaint()
  }

  onRemove() {
    const gl = this.gl
    if (!gl) return
    if (this.inst) gl.deleteBuffer(this.inst)
    if (this.corners) gl.deleteBuffer(this.corners)
    if (this.vao) gl.deleteVertexArray(this.vao)
    if (this.prog) gl.deleteProgram(this.prog)
    this.map?.off('moveend', this.onMove)
    this.gl = undefined
    this.built = null
  }
}

export function toMercator(lon: number, lat: number): [number, number] {
  const m = MercatorCoordinate.fromLngLat([lon, lat])
  return [m.x, m.y]
}
