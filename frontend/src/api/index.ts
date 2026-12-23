// 后端接口封装

// 模型清单条目
export interface ModelInfo {
  alias: string
  model: string
  provider: string
  available: boolean
}

// 会话条目
export interface SessionInfo {
  id: string
  title: string
  created_at: string
  updated_at: string
}

// 历史消息（服务端存储形态）；解答消息附带的语音与动画是多版本列表
export interface SpeechVersion {
  id: number
  message_id: number
  path: string
  created_at: string
  url: string
}

export interface MessageInfo {
  id: number
  role: 'user' | 'assistant'
  content: string
  image_url: string
  model: string
  created_at: string
  speeches?: SpeechVersion[]
  tasks?: AnimTask[]
}

// SSE 事件类型，与后端 solve 路由的事件约定一致
export type SolveEvent =
  | {
      event: 'stage'
      data: { stage: string; status: string; label: string; markdown?: string; model?: string }
    }
  | { event: 'delta'; data: { text: string } }
  | { event: 'tool'; data: { name: string; label: string; summary: string } }
  | {
      event: 'done'
      data: {
        session_id: string | null
        message_id: number | null
        model: string
        reused?: boolean
        kb_used?: boolean
      }
    }
  | { event: 'error'; data: { message: string } }

export async function fetchModels(): Promise<{ default: string; models: ModelInfo[] }> {
  const resp = await fetch('/api/models')
  if (!resp.ok) throw new Error(`获取模型清单失败：HTTP ${resp.status}`)
  return resp.json()
}

export async function createSession(): Promise<{ id: string }> {
  const resp = await fetch('/api/sessions', { method: 'POST' })
  if (!resp.ok) throw new Error(`创建会话失败：HTTP ${resp.status}`)
  return resp.json()
}

export async function listSessions(): Promise<{ sessions: SessionInfo[] }> {
  const resp = await fetch('/api/sessions')
  if (!resp.ok) throw new Error(`获取会话列表失败：HTTP ${resp.status}`)
  return resp.json()
}

export async function getSession(id: string): Promise<SessionInfo & { messages: MessageInfo[] }> {
  const resp = await fetch(`/api/sessions/${id}`)
  if (!resp.ok) throw new Error(`获取会话失败：HTTP ${resp.status}`)
  return resp.json()
}

// 提交题目并流式接收解题过程
export async function solveStream(
  input: {
    sessionId: string | null
    text: string
    image: Blob | null
    model: string
  },
  onEvent: (ev: SolveEvent) => void,
): Promise<void> {
  const form = new FormData()
  form.append('text', input.text)
  form.append('model', input.model)
  if (input.image) form.append('image', input.image, 'upload.jpg')
  const path = input.sessionId
    ? `/api/sessions/${input.sessionId}/solve`
    : '/api/solve'
  const resp = await fetch(path, { method: 'POST', body: form })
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

// 生成讲解语音（幂等：已有版本直接返回），返回该消息的语音版本
export async function requestSpeech(messageId: number): Promise<{ versions: SpeechVersion[] }> {
  const resp = await fetch(`/api/messages/${messageId}/speech`, { method: 'POST' })
  if (!resp.ok) {
    const detail = await resp.json().catch(() => null)
    throw new Error(detail?.detail ?? `语音生成失败：HTTP ${resp.status}`)
  }
  return resp.json()
}

// 动画渲染任务
export interface AnimTask {
  id: number
  status: 'pending' | 'rendering' | 'success' | 'failed'
  attempt: number
  error: string
  video_path: string
  video_url?: string
}

// 为解答创建一次全新的动画渲染任务，返回任务 ID，进度经 fetchTask 轮询
export async function requestAnimation(messageId: number): Promise<{ task_id: number }> {
  const resp = await fetch(`/api/messages/${messageId}/animation`, { method: 'POST' })
  if (!resp.ok) {
    const detail = await resp.json().catch(() => null)
    throw new Error(detail?.detail ?? `创建动画任务失败：HTTP ${resp.status}`)
  }
  return resp.json()
}

export async function fetchTask(taskId: number): Promise<AnimTask> {
  const resp = await fetch(`/api/tasks/${taskId}`)
  if (!resp.ok) {
    const detail = await resp.json().catch(() => null)
    throw new Error(detail?.detail ?? `查询任务失败：HTTP ${resp.status}`)
  }
  return resp.json()
}

// 某条解答消息最近一次动画任务（刷新后恢复进度用）
export async function fetchLatestTask(messageId: number): Promise<AnimTask> {
  const resp = await fetch(`/api/messages/${messageId}/tasks/latest`)
  if (!resp.ok) {
    const detail = await resp.json().catch(() => null)
    throw new Error(detail?.detail ?? `查询任务失败：HTTP ${resp.status}`)
  }
  return resp.json()
}

// 删除一次动画任务及其成片
export async function deleteTask(taskId: number): Promise<void> {
  const resp = await fetch(`/api/tasks/${taskId}`, { method: 'DELETE' })
  if (!resp.ok) throw new Error(`删除动画失败：HTTP ${resp.status}`)
}

// 删除会话及其全部关联数据
export async function deleteSession(sessionId: string): Promise<void> {
  const resp = await fetch(`/api/sessions/${sessionId}`, { method: 'DELETE' })
  if (!resp.ok) throw new Error(`删除会话失败：HTTP ${resp.status}`)
}

// ---------- 知识库 ----------

export interface KbDocument {
  id: string
  filename: string
  file_type: string
  size: number
  status: 'pending' | 'parsing' | 'ready' | 'failed'
  error?: string
  markdown?: string
  chunk_count: number
  created_at: string
}

export async function uploadKbDocument(file: File): Promise<KbDocument> {
  const form = new FormData()
  form.append('file', file)
  const resp = await fetch('/api/kb/documents', { method: 'POST', body: form })
  if (!resp.ok) {
    const detail = await resp.json().catch(() => null)
    throw new Error(detail?.detail ?? `上传失败：HTTP ${resp.status}`)
  }
  return resp.json()
}

export async function fetchKbDocuments(): Promise<KbDocument[]> {
  const resp = await fetch('/api/kb/documents')
  if (!resp.ok) throw new Error(`获取知识库列表失败：HTTP ${resp.status}`)
  return resp.json()
}

export async function deleteKbDocument(id: string): Promise<void> {
  const resp = await fetch(`/api/kb/documents/${id}`, { method: 'DELETE' })
  if (!resp.ok) throw new Error(`删除失败：HTTP ${resp.status}`)
}
