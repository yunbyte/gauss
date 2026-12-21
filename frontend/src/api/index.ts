// 后端接口封装

// 模型清单条目
export interface ModelInfo {
  alias: string
  model: string
  provider: string
  available: boolean
}

// SSE 事件类型，与后端 routes_solve 的事件约定一致
export type SolveEvent =
  | {
      event: 'stage'
      data: { stage: string; status: string; label: string; markdown?: string; model?: string }
    }
  | { event: 'delta'; data: { text: string } }
  | { event: 'done'; data: { model: string } }
  | { event: 'error'; data: { message: string } }

export async function fetchModels(): Promise<{ default: string; models: ModelInfo[] }> {
  const resp = await fetch('/api/models')
  if (!resp.ok) throw new Error(`获取模型清单失败：HTTP ${resp.status}`)
  return resp.json()
}

// 提交题目并流式接收解题过程
export async function solveStream(
  input: { text: string; image: Blob | null; model: string },
  onEvent: (ev: SolveEvent) => void,
): Promise<void> {
  const form = new FormData()
  form.append('text', input.text)
  form.append('model', input.model)
  if (input.image) form.append('image', input.image, 'upload.jpg')
  const resp = await fetch('/api/solve', { method: 'POST', body: form })
  if (!resp.ok || !resp.body) {
    const detail = await resp.json().catch(() => null)
    throw new Error(detail?.detail ?? `请求失败：HTTP ${resp.status}`)
  }
  const reader = resp.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  for (;;) {
    const { done, value } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })
    let sep = buffer.indexOf('\n\n')
    while (sep >= 0) {
      const block = buffer.slice(0, sep)
      buffer = buffer.slice(sep + 2)
      const ev = parseEventBlock(block)
      if (ev) onEvent(ev)
      sep = buffer.indexOf('\n\n')
    }
  }
}

// 解析一段 SSE 事件块（event: 行 + data: 行）
function parseEventBlock(block: string): SolveEvent | null {
  let name = 'message'
  const dataLines: string[] = []
  for (const line of block.split('\n')) {
    if (line.startsWith('event: ')) name = line.slice(7).trim()
    else if (line.startsWith('data: ')) dataLines.push(line.slice(6))
  }
  if (!dataLines.length) return null
  return { event: name, data: JSON.parse(dataLines.join('\n')) } as SolveEvent
}
