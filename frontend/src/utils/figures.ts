// 解答里 gauss-figure 块的静态渲染：后端核对过的 JSON 画成内联 SVG。
// 后端已做过完整核对（表达式解析、关键点在曲线上、数字合法）并补好
// 曲线采样点，这里只做轻量结构检查后纯绘制；解析失败返回 null，调用
// 方把整块隐掉（宁缺毋滥），不做降级提示。

export interface FigureData {
  kind: 'graph' | 'numberline' | 'bar' | 'line' | 'pie'
}

const PALETTE = ['#4da3ff', '#ff6b6b', '#52c41a', '#f4c542']
const INK = 'currentColor'
const GRID = 'rgba(128,128,128,0.18)'
const AXIS = 'rgba(128,128,128,0.55)'
const FONT = 12

function esc(value: string): string {
  return String(value).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
}

function num(value: unknown): number | null {
  const out = typeof value === 'number' ? value : Number(value)
  return Number.isFinite(out) ? out : null
}

function text(x: number, y: number, content: string, extra = ''): string {
  return `<text x="${x}" y="${y}" font-size="${FONT}" fill="${INK}" ${extra}>${esc(content)}</text>`
}

function line(x1: number, y1: number, x2: number, y2: number, stroke: string, width = 1, extra = ''): string {
  return `<line x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" stroke="${stroke}" stroke-width="${width}" ${extra}/>`
}

function round(value: number, digits = 6): string {
  return String(Math.round(value * 10 ** digits) / 10 ** digits)
}

// ---------- 函数图像 ----------

function renderGraph(data: Record<string, unknown>): string | null {
  const curves = Array.isArray(data.curves) ? data.curves : []
  if (!curves.length) return null
  const range = Array.isArray(data.range) && data.range.length === 2 ? data.range : [-8, 8]
  const low = num(range[0])
  const high = num(range[1])
  if (low === null || high === null || low >= high) return null

  const W = 440
  const H = 300
  const pad = 10
  const scale = Math.min((W - pad * 2) / (high - low), (H - pad * 2) / 16)
  // 数学坐标 → 像素：x 居中，y 以 0 为中心
  const cx = (x: number): number => pad + (x - low) * ((W - pad * 2) / (high - low))
  const cy = (y: number): number => H / 2 - y * scale

  const parts: string[] = []
  // 网格与刻度：步长随范围自适应（1/2/5）
  const span = high - low
  const step = span > 20 ? 5 : span > 10 ? 2 : 1
  const x0 = Math.ceil(low / step) * step
  for (let tick = x0; tick <= high + 1e-9; tick += step) {
    const px = cx(tick)
    parts.push(line(px, 0, px, H, GRID, 1))
    if (Math.abs(tick) > 1e-9) parts.push(text(px + 2, H / 2 + 14, round(tick), 'opacity="0.6"'))
  }
  for (let tick = -8; tick <= 8; tick += step) {
    const py = cy(tick)
    if (py < 0 || py > H) continue
    parts.push(line(0, py, W, py, GRID, 1))
    if (Math.abs(tick) > 1e-9) parts.push(text(cx(0) + 4, py - 3, round(tick), 'opacity="0.6"'))
  }
  // 坐标轴
  parts.push(line(0, cy(0), W, cy(0), AXIS, 1.5))
  parts.push(line(cx(0), 0, cx(0), H, AXIS, 1.5))

  curves.forEach((curve: unknown, index: number) => {
    const segments = (curve as Record<string, unknown>)?.segments
    if (!Array.isArray(segments)) return
    const color = PALETTE[index % PALETTE.length]
    for (const seg of segments) {
      if (!Array.isArray(seg) || seg.length < 2) continue
      const d = seg
        .map((point: unknown, i: number) => {
          const pair = point as unknown[]
          const px = num(pair?.[0])
          const py = num(pair?.[1])
          if (px === null || py === null) return ''
          return `${i === 0 ? 'M' : 'L'}${round(cx(px))},${round(cy(py))}`
        })
        .join('')
      parts.push(`<path d="${d}" fill="none" stroke="${color}" stroke-width="2.5"/>`)
    }
    const expr = (curve as Record<string, unknown>)?.expr
    if (typeof expr === 'string') {
      parts.push(text(W - pad - 4, 16 + index * 16, expr, `text-anchor="end" fill="${color}"`))
    }
  })

  const points = Array.isArray(data.points) ? data.points : []
  for (const point of points) {
    const record = point as Record<string, unknown>
    const px = num(record?.x)
    const py = num(record?.y)
    if (px === null || py === null || px < low || px > high) continue
    const sx = cx(px)
    const sy = cy(py)
    if (sy < 0 || sy > H) continue
    parts.push(`<circle cx="${round(sx)}" cy="${round(sy)}" r="3.5" fill="#ff6b6b"/>`)
    const label = typeof record?.label === 'string' ? record.label : ''
    if (label) parts.push(text(sx + 6, sy - 6, label, 'fill="#ff6b6b"'))
  }
  return `<svg viewBox="0 0 ${W} ${H}" xmlns="http://www.w3.org/2000/svg">${parts.join('')}</svg>`
}

// ---------- 数轴 ----------

function renderNumberline(data: Record<string, unknown>): string | null {
  const intervals = Array.isArray(data.intervals) ? data.intervals : []
  if (!intervals.length) return null
  // 有界的端点先收集起来定轴范围；无界端由箭头表达
  const bounded: number[] = []
  for (const item of intervals) {
    const record = item as Record<string, unknown>
    if (record?.from !== '-∞') {
      const low = num(record?.from)
      if (low === null) return null
      bounded.push(low)
    }
    if (record?.to !== '∞') {
      const high = num(record?.to)
      if (high === null) return null
      bounded.push(high)
    }
  }
  if (!bounded.length) return null
  const W = 440
  const H = 120
  const pad = 28
  const axisY = 64
  let low = Math.min(...bounded) - 1
  let high = Math.max(...bounded) + 1
  low = Math.min(low, -5)
  high = Math.max(high, 5)
  const cx = (x: number): number => pad + (x - low) * ((W - pad * 2) / (high - low))

  const parts: string[] = [line(0, axisY, W, axisY, AXIS, 1.5)]
  parts.push(`<path d="M${W - 2},${axisY} l-8,-4 v8 z" fill="${AXIS}"/>`)
  parts.push(`<path d="M2,${axisY} l8,-4 v8 z" fill="${AXIS}"/>`)
  const step = high - low > 12 ? 2 : 1
  const start = Math.ceil(low / step) * step
  for (let tick = start; tick <= high + 1e-9; tick += step) {
    const px = cx(tick)
    parts.push(line(px, axisY - 5, px, axisY + 5, AXIS, 1))
    parts.push(text(px, axisY + 22, round(tick), 'text-anchor="middle" opacity="0.7"'))
  }
  const color = PALETTE[0]
  for (const item of intervals) {
    const record = item as Record<string, unknown>
    const negInf = record?.from === '-∞'
    const posInf = record?.to === '∞'
    const from = negInf ? null : num(record?.from)
    const to = posInf ? null : num(record?.to)
    if (!negInf && from === null) return null
    if (!posInf && to === null) return null
    const x1 = negInf ? pad + 2 : cx(from as number)
    const x2 = posInf ? W - pad - 2 : cx(to as number)
    parts.push(
      `<line x1="${round(x1)}" y1="${axisY}" x2="${round(x2)}" y2="${axisY}" stroke="${color}" stroke-width="5" opacity="0.55"/>`,
    )
    if (negInf) parts.push(`<path d="M${x1},${axisY} l9,-5 v10 z" fill="${color}" opacity="0.75"/>`)
    else {
      const open = record?.from_open !== false
      parts.push(
        open
          ? `<circle cx="${round(x1)}" cy="${axisY}" r="4.5" fill="#fff" stroke="${color}" stroke-width="2"/>`
          : `<circle cx="${round(x1)}" cy="${axisY}" r="4.5" fill="${color}"/>`,
      )
    }
    if (posInf) parts.push(`<path d="M${x2},${axisY} l-9,-5 v10 z" fill="${color}" opacity="0.75"/>`)
    else {
      const open = record?.to_open !== false
      parts.push(
        open
          ? `<circle cx="${round(x2)}" cy="${axisY}" r="4.5" fill="#fff" stroke="${color}" stroke-width="2"/>`
          : `<circle cx="${round(x2)}" cy="${axisY}" r="4.5" fill="${color}"/>`,
      )
    }
  }
  const label = typeof data.label === 'string' && data.label ? text(W / 2, 24, data.label, 'text-anchor="middle" opacity="0.8"') : ''
  return `<svg viewBox="0 0 ${W} ${H}" xmlns="http://www.w3.org/2000/svg">${label}${parts.join('')}</svg>`
}

// ---------- 条形图 ----------

function renderBar(data: Record<string, unknown>): string | null {
  const categories = Array.isArray(data.categories) ? (data.categories as unknown[]).map(String) : []
  const values = Array.isArray(data.values) ? data.values.map(num) : []
  if (!categories.length || values.some((v) => v === null)) return null
  const W = 440
  const H = 300
  const padL = 44
  const padB = 34
  const padT = data.title ? 30 : 14
  const maxV = Math.max(...(values as number[]), 1)
  const niceMax = maxV % 5 === 0 ? maxV : Math.ceil(maxV / 5) * 5
  const scale = (H - padT - padB) / niceMax
  const slot = (W - padL - 16) / categories.length
  const barW = Math.min(slot * 0.62, 56)
  const parts: string[] = [line(padL, padT, padL, H - padB, AXIS, 1.5), line(padL, H - padB, W - 12, H - padB, AXIS, 1.5)]
  // y 刻度：5 档
  for (let i = 0; i <= 5; i++) {
    const value = Math.round((niceMax / 5) * i)
    const py = H - padB - value * scale
    parts.push(line(padL, py, W - 12, py, i === 0 ? AXIS : GRID, 1))
    parts.push(text(padL - 6, py + 4, String(value), 'text-anchor="end" opacity="0.7"'))
  }
  if (typeof data.ylabel === 'string' && data.ylabel) {
    parts.push(text(padL - 34, padT + 4, data.ylabel, 'opacity="0.7"'))
  }
  categories.forEach((category: string, i: number) => {
    const value = values[i] as number
    const cx = padL + slot * i + slot / 2
    const barTop = H - padB - value * scale
    parts.push(`<rect x="${round(cx - barW / 2)}" y="${round(barTop)}" width="${round(barW)}" height="${round(Math.max(value * scale, 1))}" fill="${PALETTE[0]}" opacity="0.85"/>`)
    parts.push(text(cx, barTop - 5, String(value), 'text-anchor="middle"'))
    parts.push(text(cx, H - padB + 16, category, 'text-anchor="middle"'))
  })
  const title = typeof data.title === 'string' && data.title ? text(W / 2, 18, data.title, 'text-anchor="middle"') : ''
  return `<svg viewBox="0 0 ${W} ${H}" xmlns="http://www.w3.org/2000/svg">${title}${parts.join('')}</svg>`
}

// ---------- 折线图 ----------

function renderLine(data: Record<string, unknown>): string | null {
  const xlabels = Array.isArray(data.xlabels) ? (data.xlabels as unknown[]).map(String) : []
  const series = Array.isArray(data.series) ? data.series : []
  if (xlabels.length < 2 || !series.length) return null
  const parsed = series.map((item: unknown) => {
    const record = item as Record<string, unknown>
    const values = Array.isArray(record?.values) ? record.values.map(num) : []
    return { name: typeof record?.name === 'string' ? record.name : '', values }
  })
  if (parsed.some((s) => s.values.length !== xlabels.length || s.values.some((v) => v === null))) return null
  const W = 440
  const H = 300
  const padL = 44
  const padB = 34
  const padT = data.title ? 30 : 14
  const all = parsed.flatMap((s) => s.values as number[])
  const maxV = Math.max(...all, 1)
  const niceMax = maxV % 5 === 0 ? maxV : Math.ceil(maxV / 5) * 5
  const scale = (H - padT - padB) / niceMax
  const slot = (W - padL - 20) / (xlabels.length - 1)
  const cx = (i: number): number => padL + slot * i
  const cy = (v: number): number => H - padB - v * scale
  const parts: string[] = [line(padL, padT, padL, H - padB, AXIS, 1.5), line(padL, H - padB, W - 12, H - padB, AXIS, 1.5)]
  for (let i = 0; i <= 5; i++) {
    const value = Math.round((niceMax / 5) * i)
    const py = H - padB - value * scale
    parts.push(line(padL, py, W - 12, py, i === 0 ? AXIS : GRID, 1))
    parts.push(text(padL - 6, py + 4, String(value), 'text-anchor="end" opacity="0.7"'))
  }
  xlabels.forEach((label, i) => {
    parts.push(text(cx(i), H - padB + 16, label, 'text-anchor="middle"'))
  })
  parsed.forEach((s, si) => {
    const color = PALETTE[si % PALETTE.length]
    const d = (s.values as number[]).map((v, i) => `${i === 0 ? 'M' : 'L'}${round(cx(i))},${round(cy(v))}`).join('')
    parts.push(`<path d="${d}" fill="none" stroke="${color}" stroke-width="2.5"/>`)
    ;(s.values as number[]).forEach((v, i) => {
      parts.push(`<circle cx="${round(cx(i))}" cy="${round(cy(v))}" r="3" fill="${color}"/>`)
    })
    if (s.name) parts.push(text(W - 14, 18 + si * 16, s.name, `text-anchor="end" fill="${color}"`))
  })
  const title = typeof data.title === 'string' && data.title ? text(W / 2, 18, data.title, 'text-anchor="middle"') : ''
  return `<svg viewBox="0 0 ${W} ${H}" xmlns="http://www.w3.org/2000/svg">${title}${parts.join('')}</svg>`
}

// ---------- 扇形图 ----------

function renderPie(data: Record<string, unknown>): string | null {
  const labels = Array.isArray(data.labels) ? (data.labels as unknown[]).map(String) : []
  const values = Array.isArray(data.values) ? data.values.map(num) : []
  if (labels.length < 2 || values.some((v) => v === null)) return null
  const nums = values as number[]
  if (nums.some((v) => v < 0)) return null
  const total = nums.reduce((a, b) => a + b, 0)
  if (total <= 0) return null
  const W = 440
  const H = 280
  const cx = 150
  const cy = H / 2
  const r = 100
  const parts: string[] = []
  let angle = -Math.PI / 2
  nums.forEach((value, i) => {
    const slice = (value / total) * Math.PI * 2
    const next = angle + slice
    const x1 = cx + r * Math.cos(angle)
    const y1 = cy + r * Math.sin(angle)
    const x2 = cx + r * Math.cos(next)
    const y2 = cy + r * Math.sin(next)
    const large = slice > Math.PI ? 1 : 0
    const color = PALETTE[i % PALETTE.length]
    parts.push(
      `<path d="M${cx},${cy} L${round(x1)},${round(y1)} A${r},${r} 0 ${large} 1 ${round(x2)},${round(y2)} Z" fill="${color}" opacity="0.85" stroke="#fff" stroke-width="1"/>`,
    )
    const mid = angle + slice / 2
    if (slice / (Math.PI * 2) > 0.04) {
      const px = cx + (r + 18) * Math.cos(mid)
      const py = cy + (r + 18) * Math.sin(mid)
      const percent = Math.round((value / total) * 100)
      parts.push(text(px, py + 4, `${percent}%`, 'text-anchor="middle"'))
    }
    angle = next
  })
  labels.forEach((label, i) => {
    const color = PALETTE[i % PALETTE.length]
    const lx = 292
    const ly = 84 + i * 22
    parts.push(`<rect x="${lx}" y="${ly - 10}" width="12" height="12" fill="${color}" opacity="0.85"/>`)
    parts.push(text(lx + 18, ly, label))
  })
  const title = typeof data.title === 'string' && data.title ? text(W / 2, 20, data.title, 'text-anchor="middle"') : ''
  return `<svg viewBox="0 0 ${W} ${H}" xmlns="http://www.w3.org/2000/svg">${title}${parts.join('')}</svg>`
}

// ---------- 几何示意图 ----------

// 点、连线、辅助虚线与标注全部来自后端核对过的数据（角度/直角/等长
// 已与坐标核对过），这里只负责把数学坐标铺到画布上画出来。
function renderGeometry(data: Record<string, unknown>): string | null {
  const rawPoints = data.points
  if (typeof rawPoints !== 'object' || rawPoints === null) return null
  const names = Object.keys(rawPoints)
  if (names.length < 3) return null
  const points: Record<string, [number, number]> = {}
  for (const name of names) {
    const coords = (rawPoints as Record<string, unknown>)[name] as unknown[]
    const x = num(coords?.[0])
    const y = num(coords?.[1])
    if (x === null || y === null) return null
    points[name] = [x, y]
  }

  const W = 440
  const H = 300
  const pad = 40
  const values = Object.values(points)
  const xs = values.map((c) => c[0])
  const ys = values.map((c) => c[1])
  const circleBox = data.circle as Record<string, unknown> | undefined
  const circleBoxCenter = typeof circleBox?.center === 'string' ? circleBox.center : ''
  const circleBoxRadius = num(circleBox?.r)
  if (circleBoxCenter && points[circleBoxCenter] && circleBoxRadius !== null) {
    const cc = points[circleBoxCenter]
    xs.push(cc[0] - circleBoxRadius, cc[0] + circleBoxRadius)
    ys.push(cc[1] - circleBoxRadius, cc[1] + circleBoxRadius)
  }
  const minX = Math.min(...xs)
  const maxX = Math.max(...xs)
  const minY = Math.min(...ys)
  const maxY = Math.max(...ys)
  const scale = Math.min((W - pad * 2) / Math.max(maxX - minX, 1), (H - pad * 2) / Math.max(maxY - minY, 1))
  // 数学坐标 → 像素（y 向下翻转），居中铺满
  const cx = (x: number): number => pad + (x - minX) * scale + ((W - pad * 2) - (maxX - minX) * scale) / 2
  const cy = (y: number): number => pad + (maxY - y) * scale + ((H - pad * 2) - (maxY - minY) * scale) / 2
  const P = (name: string): [number, number] => {
    const coords = points[name]
    if (!coords) return [pad, pad]
    return [cx(coords[0]), cy(coords[1])]
  }

  const parts: string[] = []
  // 圆（如有）：先画圆再画线段，线段压在圆上方
  const circleInfo = data.circle as Record<string, unknown> | undefined
  if (circleInfo && typeof circleInfo.center === 'string' && points[circleInfo.center]) {
    const [ccx, ccy] = P(circleInfo.center)
    const radius = num(circleInfo.r)
    if (radius !== null) {
      parts.push(`<circle cx="${round(ccx)}" cy="${round(ccy)}" r="${round(radius * scale)}" fill="none" stroke="${INK}" stroke-width="2"/>`)
    }
  }
  const drawPair = (pair: unknown[], dashed: boolean, stroke: string, width: number): void => {
    const a = typeof pair[0] === 'string' && points[pair[0]] ? P(pair[0]) : null
    const b = typeof pair[1] === 'string' && points[pair[1]] ? P(pair[1]) : null
    if (!a || !b) return
    const dash = dashed ? ' stroke-dasharray="7 5"' : ''
    parts.push(line(a[0], a[1], b[0], b[1], stroke, width, dash))
  }
  for (const seg of Array.isArray(data.segments) ? (data.segments as unknown[]) : []) {
    if (Array.isArray(seg)) drawPair(seg, false, INK, 2)
  }
  for (const seg of Array.isArray(data.aux) ? (data.aux as unknown[]) : []) {
    if (Array.isArray(seg)) drawPair(seg, true, '#9aa5b5', 1.8)
  }

  // 角标记：顶点处画小弧 + 标注文字
  for (const item of Array.isArray(data.angles) ? (data.angles as unknown[]) : []) {
    const record = item as Record<string, unknown>
    const at = typeof record?.at === 'string' ? record.at : ''
    const to1 = typeof record?.to1 === 'string' ? record.to1 : ''
    const to2 = typeof record?.to2 === 'string' ? record.to2 : ''
    if (!points[at] || !points[to1] || !points[to2]) continue
    const [vx, vy] = P(at)
    const angleOf = (name: string): number => Math.atan2(P(name)[1] - vy, P(name)[0] - vx)
    const a1 = angleOf(to1)
    const a2 = angleOf(to2)
    // 取劣角方向（夹角 ≤ 180°）
    let delta = a2 - a1
    while (delta > Math.PI) delta -= Math.PI * 2
    while (delta < -Math.PI) delta += Math.PI * 2
    const r = 24
    const arcPath = `M ${round(vx + r * Math.cos(a1))},${round(vy + r * Math.sin(a1))} ` +
      `A ${r},${r} 0 0 ${delta > 0 ? 1 : 0} ${round(vx + r * Math.cos(a2))},${round(vy + r * Math.sin(a2))}`
    parts.push(`<path d="${arcPath}" fill="none" stroke="#f4c542" stroke-width="2"/>`)
    const mid = a1 + delta / 2
    const label = typeof record?.text === 'string' && record.text ? record.text : ''
    if (label) {
      parts.push(text(vx + (r + 16) * Math.cos(mid) - 10, vy + (r + 16) * Math.sin(mid) + 4, label, 'fill="#f4c542"'))
    }
  }

  // 直角标记：顶点处的小方块
  for (const item of Array.isArray(data.rights) ? (data.rights as unknown[]) : []) {
    const record = item as Record<string, unknown>
    const at = typeof record?.at === 'string' ? record.at : ''
    const to1 = typeof record?.to1 === 'string' ? record.to1 : ''
    const to2 = typeof record?.to2 === 'string' ? record.to2 : ''
    if (!points[at] || !points[to1] || !points[to2]) continue
    const [vx, vy] = P(at)
    const size = 11
    const u1: [number, number] = [points[to1][0] - points[at][0], points[to1][1] - points[at][1]]
    const u2: [number, number] = [points[to2][0] - points[at][0], points[to2][1] - points[at][1]]
    const n1 = Math.hypot(...u1) || 1
    const n2 = Math.hypot(...u2) || 1
    const d1: [number, number] = [(u1[0] / n1) * size, (u1[1] / n1) * size]
    const d2: [number, number] = [(u2[0] / n2) * size, (u2[1] / n2) * size]
    const path = `M ${round(vx + d1[0])},${round(vy + d1[1])} L ${round(vx + d1[0] + d2[0])},${round(vy + d1[1] + d2[1])} L ${round(vx + d2[0])},${round(vy + d2[1])}`
    parts.push(`<path d="${path}" fill="none" stroke="#f4c542" stroke-width="1.6"/>`)
  }

  // 等长标记：每组各线段中点画一道垂直短刻线
  for (const group of Array.isArray(data.equals) ? (data.equals as unknown[]) : []) {
    if (!Array.isArray(group)) continue
    for (const pair of group as unknown[]) {
      if (!Array.isArray(pair)) continue
      const a = typeof pair[0] === 'string' && points[pair[0]] ? P(pair[0]) : null
      const b = typeof pair[1] === 'string' && points[pair[1]] ? P(pair[1]) : null
      if (!a || !b) continue
      const mx = (a[0] + b[0]) / 2
      const my = (a[1] + b[1]) / 2
      const len = Math.hypot(b[0] - a[0], b[1] - a[1]) || 1
      const ux = (b[0] - a[0]) / len
      const uy = (b[1] - a[1]) / len
      parts.push(line(mx - uy * 5, my + ux * 5, mx + uy * 5, my - ux * 5, '#52c41a', 2))
    }
  }

  // 点与名称
  for (const name of names) {
    const coords = points[name]
    if (!coords) continue
    const [px, py] = P(name)
    parts.push(`<circle cx="${round(px)}" cy="${round(py)}" r="2.6" fill="${INK}"/>`)
    const away: [number, number] = [px - cx(coords[0]), py - cy(coords[1])]
    const norm = Math.hypot(...away) || 1
    parts.push(text(px + (away[0] / norm) * 12 - 4, py + (away[1] / norm) * 12 + 4, name))
  }
  return `<svg viewBox="0 0 ${W} ${H}" xmlns="http://www.w3.org/2000/svg">${parts.join('')}</svg>`
}

const RENDERERS: Record<string, (data: Record<string, unknown>) => string | null> = {
  graph: renderGraph,
  numberline: renderNumberline,
  bar: renderBar,
  line: renderLine,
  pie: renderPie,
  geometry: renderGeometry,
}

/** gauss-figure 代码块内容 → 内联 SVG；数据不完整或不认得就返回 null。 */
export function renderFigure(source: string): string | null {
  let data: unknown
  try {
    data = JSON.parse(source)
  } catch {
    return null
  }
  if (typeof data !== 'object' || data === null) return null
  const record = data as Record<string, unknown>
  const renderer = RENDERERS[record.kind as string]
  if (!renderer) return null
  try {
    return renderer(record)
  } catch {
    return null
  }
}
