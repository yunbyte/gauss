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

// 历史消息（服务端存储形态）；解答消息附带的讲题视频任务供刷新恢复
export interface MessageInfo {
  id: number
  role: 'user' | 'assistant'
  content: string
  image_url: string
  model: string
  created_at: string
  videos?: VideoTask[]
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
        kb_refs?: KbRef[]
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

// 讲题视频任务：语音与动画统一的讲解产物，stage 字段透出当前卡点
// （storyboard 分镜 / audio 配音 / render 渲染 / fallback 保底 / subtitle 字幕）
export interface VideoTask {
  id: number
  message_id: number
  status: 'pending' | 'running' | 'success' | 'failed'
  stage: string
  attempt: number
  error: string
  video_path: string
  video_url?: string
}

// 创建讲题视频任务（幂等：已有成功成片或进行中任务时直接返回既有任务）
export async function requestVideo(messageId: number): Promise<VideoTask> {
  const resp = await fetch(`/api/messages/${messageId}/video`, { method: 'POST' })
  if (!resp.ok) {
    const detail = await resp.json().catch(() => null)
    throw new Error(detail?.detail ?? `创建视频任务失败：HTTP ${resp.status}`)
  }
  return resp.json()
}

export async function fetchVideo(videoId: number): Promise<VideoTask> {
  const resp = await fetch(`/api/videos/${videoId}`)
  if (!resp.ok) {
    const detail = await resp.json().catch(() => null)
    throw new Error(detail?.detail ?? `查询视频任务失败：HTTP ${resp.status}`)
  }
  return resp.json()
}

// 删除讲题视频任务及其成片
export async function deleteVideo(videoId: number): Promise<void> {
  const resp = await fetch(`/api/videos/${videoId}`, { method: 'DELETE' })
  if (!resp.ok) throw new Error(`删除视频失败：HTTP ${resp.status}`)
}

// 删除会话及其全部关联数据
export async function deleteSession(sessionId: string): Promise<void> {
  const resp = await fetch(`/api/sessions/${sessionId}`, { method: 'DELETE' })
  if (!resp.ok) throw new Error(`删除会话失败：HTTP ${resp.status}`)
}

// ---------- 知识库 ----------

// 回答下方展示的引用来源：文档名 + 题号或标题
export interface KbRef {
  document: string
  locator: string
  kind: 'question' | 'answer' | 'section'
}

// 文档类型与状态由后端核对流程定义：
// 状态流转 pending → parsing → review（待核对）→ indexing → ready，任一步可 failed
export interface KbDocument {
  id: string
  filename: string
  file_type: string
  size: number
  status: 'pending' | 'parsing' | 'review' | 'indexing' | 'ready' | 'failed'
  error?: string
  markdown?: string
  doc_kind?: 'paper' | 'answer' | 'notes'
  pages?: number
  answer_doc_id?: string | null
  answer_filename?: string | null
  chunk_count: number
  created_at: string
}

// 核对页的一个块；suspicious 是服务端算好的可疑原因列表
export interface KbChunk {
  seq: number
  kind: string
  q_from: number | null
  q_to: number | null
  title: string
  page_from: number | null
  page_to: number | null
  text: string
  suspicious: string[]
}

export interface KbReview {
  id: string
  filename: string
  file_type: string
  doc_kind: string
  status: string
  pages: number
  suspicious_count: number
  chunks: KbChunk[]
}

export async function uploadKbDocument(file: File, pages = '', docKind = ''): Promise<KbDocument> {
  const form = new FormData()
  form.append('file', file)
  if (pages) form.append('pages', pages)
  if (docKind) form.append('doc_kind', docKind)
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

export async function fetchKbReview(id: string): Promise<KbReview> {
  const resp = await fetch(`/api/kb/documents/${id}/review`)
  if (!resp.ok) {
    const detail = await resp.json().catch(() => null)
    throw new Error(detail?.detail ?? `获取核对数据失败：HTTP ${resp.status}`)
  }
  return resp.json()
}

export async function putKbChunks(id: string, chunks: KbChunk[]): Promise<KbReview> {
  const resp = await fetch(`/api/kb/documents/${id}/chunks`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ chunks }),
  })
  if (!resp.ok) {
    const detail = await resp.json().catch(() => null)
    throw new Error(detail?.detail ?? `保存修改失败：HTTP ${resp.status}`)
  }
  return resp.json()
}

export async function resplitKbDocument(id: string, docKind: string): Promise<KbReview> {
  const resp = await fetch(`/api/kb/documents/${id}/resplit`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ doc_kind: docKind }),
  })
  if (!resp.ok) {
    const detail = await resp.json().catch(() => null)
    throw new Error(detail?.detail ?? `重新切分失败：HTTP ${resp.status}`)
  }
  return resp.json()
}

export async function confirmKbDocument(id: string): Promise<KbDocument> {
  const resp = await fetch(`/api/kb/documents/${id}/confirm`, { method: 'POST' })
  if (!resp.ok) {
    const detail = await resp.json().catch(() => null)
    throw new Error(detail?.detail ?? `确认入库失败：HTTP ${resp.status}`)
  }
  return resp.json()
}

export async function reopenKbDocument(id: string): Promise<KbReview> {
  const resp = await fetch(`/api/kb/documents/${id}/reopen`, { method: 'POST' })
  if (!resp.ok) {
    const detail = await resp.json().catch(() => null)
    throw new Error(detail?.detail ?? `重新核对失败：HTTP ${resp.status}`)
  }
  return resp.json()
}

// 配对答案文档（传 null 清除）；只允许试卷类型
export async function setKbAnswer(id: string, answerDocId: string | null): Promise<KbDocument> {
  const resp = await fetch(`/api/kb/documents/${id}/answer`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ answer_doc_id: answerDocId }),
  })
  if (!resp.ok) {
    const detail = await resp.json().catch(() => null)
    throw new Error(detail?.detail ?? `配对失败：HTTP ${resp.status}`)
  }
  return resp.json()
}

// 核对页的原图地址（后端现场渲染并缓存）
export function kbPageUrl(id: string, page: number): string {
  return `/api/kb/documents/${id}/pages/${page}`
}

export async function deleteKbDocument(id: string): Promise<void> {
  const resp = await fetch(`/api/kb/documents/${id}`, { method: 'DELETE' })
  if (!resp.ok) throw new Error(`删除失败：HTTP ${resp.status}`)
}
