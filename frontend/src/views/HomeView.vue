<script setup lang="ts">
// 聊天主页面：会话侧栏（可删除）、消息流、讲题视频与模型选择。
// 生成类任务（解题流/讲题视频）的进行时状态在 jobs 注册表里，
// 按会话与消息 ID 键控：切换会话重建消息列表后状态不丢，任务在后端
// 继续跑，切回来能看到进行中或已完成的结果。讲题视频是语音与动画
// 统一的讲解产物：旁白+板书+图形带字幕成片，每条消息至多一版。
import { computed, nextTick, onMounted, onUnmounted, reactive, ref } from 'vue'
import ChatInput from '@/components/ChatInput.vue'
import DotsMenu from '@/components/DotsMenu.vue'
import KbReview from '@/components/KbReview.vue'
import MdRender from '@/components/MdRender.vue'
import {
  createSession,
  deleteKbDocument,
  deleteSession as deleteSessionApi,
  deleteVideo,
  fetchKbDocuments,
  fetchModels,
  fetchVideo,
  getSession,
  listSessions,
  reopenKbDocument,
  requestVideo,
  setKbAnswer,
  solveStream,
  uploadKbDocument,
  type KbDocument,
  type KbRef,
  type ModelInfo,
  type SessionInfo,
  type VideoTask,
} from '@/api'
import { jobs, videoPolling, type SolveJob } from '@/jobs'
import type { ChatSendPayload } from '@/types'

interface ChatMessage {
  role: 'user' | 'assistant'
  text: string
  id?: number
  imageUrl?: string
  reused?: boolean
  kbUsed?: boolean
  kbRefs?: KbRef[]
  error?: string
}

const ACTIVE_KEY = 'gauss.activeSession'

const messages = ref<ChatMessage[]>([])
const models = ref<ModelInfo[]>([])
const currentModel = ref('')
const sessions = ref<SessionInfo[]>([])
const activeId = ref('')
const listEl = ref<HTMLElement | null>(null)
const modelsError = ref(false)

const noModelAvailable = computed(
  () => models.value.length > 0 && !models.value.some((m) => m.available),
)

const modelsHint = computed(() => {
  if (modelsError.value) return '清单获取失败'
  if (noModelAvailable.value) return '所有模型均缺密钥'
  return ''
})

// 当前会话进行中的解题流：只在流进行中渲染虚拟气泡；
// 流结束后由 finally 的服务端同步接管展示，避免双气泡
const activeSolveJob = computed<SolveJob | null>(() => {
  const job = jobs.solves.get(activeId.value)
  return job && job.streaming ? job : null
})

// 输入框忙闲按会话判定：A 会话生成中不影响 B 会话提问
const busy = computed(() => jobs.solves.get(activeId.value)?.streaming ?? false)

onMounted(async () => {
  try {
    const result = await fetchModels()
    models.value = result.models
    modelsError.value = false
    const def = result.models.find((m) => m.alias === result.default)
    currentModel.value = def?.available
      ? result.default
      : (result.models.find((m) => m.available)?.alias ?? result.default)
  } catch {
    modelsError.value = true
  }
  await refreshSessions()
  const saved = localStorage.getItem(ACTIVE_KEY)
  if (saved && sessions.value.some((s) => s.id === saved)) {
    try {
      await openSession(saved)
    } catch {
      localStorage.removeItem(ACTIVE_KEY)
      activeId.value = ''
      await refreshSessions()
    }
  }
})

async function refreshSessions() {
  try {
    sessions.value = (await listSessions()).sessions
  } catch {
    // 列表失败不打断对话
  }
}

// 服务端消息 → 本地消息形态的统一映射
function mapDetailMessages(detail: { messages: {
  id: number; role: 'user' | 'assistant'; content: string;
  image_url: string; model: string; created_at: string
}[] }): ChatMessage[] {
  return detail.messages.map((m) => ({
    role: m.role,
    text: m.content,
    id: m.id,
    imageUrl: m.image_url || undefined,
  }))
}

async function openSession(id: string) {
  const detail = await getSession(id)
  activeId.value = id
  localStorage.setItem(ACTIVE_KEY, id)
  messages.value = mapDetailMessages(detail)
  // 刷新恢复：把服务端记录的讲题视频任务灌回注册表，
  // 未完成的任务继续轮询，进度不因刷新丢失
  for (const m of detail.messages) {
    if (m.role !== 'assistant' || !m.id) continue
    if (m.videos?.length) {
      const video = m.videos[0]!
      jobs.videos.set(m.id, video)
      if (video.status === 'pending' || video.status === 'running') {
        void pollVideo(video.id, m.id)
      }
    }
  }
  await scrollToBottom(true)
}

function newSession() {
  activeId.value = ''
  localStorage.removeItem(ACTIVE_KEY)
  messages.value = []
}

// 删除会话：确认后级联清理；删的是当前会话则回到新会话状态
async function removeSession(id: string) {
  if (!window.confirm('确定删除该会话？消息与讲题视频将一并清除。')) return
  try {
    await deleteSessionApi(id)
  } catch (e) {
    window.alert(e instanceof Error ? e.message : '删除失败')
    return
  }
  jobs.solves.delete(id)
  await refreshSessions()
  if (activeId.value === id) newSession()
}

async function scrollToBottom(force = false) {
  const el = listEl.value
  if (!el) return
  const nearBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 140
  if (!force && !nearBottom) return
  await nextTick()
  el.scrollTop = el.scrollHeight
}

async function onSend(payload: ChatSendPayload) {
  if (!activeId.value) activeId.value = (await createSession()).id
  localStorage.setItem(ACTIVE_KEY, activeId.value)
  messages.value.push({
    role: 'user',
    text: payload.text,
    imageUrl: payload.imageUrl || undefined,
  })
  // job 必须是 reactive 对象：注册表里若存原始对象，后续字段变更
  // 不会触发任何界面更新（流式文本冻结、完成态不刷新的根源）
  const job = reactive<SolveJob>({
    sessionId: activeId.value,
    userText: payload.text,
    userImageUrl: payload.imageUrl || undefined,
    text: '',
    tools: [],
    streaming: true,
    stageLabel: payload.image ? '图片识别中' : '模型求解中',
  })
  jobs.solves.set(activeId.value, job)
  await scrollToBottom(true)
  // 流开始时已存在的解答 ID：用于识别「本轮新落库的解答」
  const baseline = new Set(
    messages.value.filter((m) => m.role === 'assistant' && m.id).map((m) => m.id),
  )
  // 兜底轮询：SSE 的 done 事件或流关闭信号偶发会经代理丢失，导致
  // 流循环永远挂起；每 5 秒查一次服务端，解答一旦落库就按完成处理
  const poll = setInterval(async () => {
    try {
      const detail = await getSession(job.sessionId)
      const assistant = [...detail.messages]
        .reverse()
        .find((m) => m.role === 'assistant' && !baseline.has(m.id))
      console.warn(
        `[gauss] 轮询 tick：会话 ${job.sessionId} 共 ${detail.messages.length} 条消息，` +
          `新解答 ${assistant ? '已落库(消息' + assistant.id + ')' : '未落库'}`,
      )
      if (!assistant) return
      clearInterval(poll)
      console.warn('[gauss] 轮询触发收尾：按服务端数据恢复')
      job.streaming = false
      job.text = assistant.content
      job.model = assistant.model
      job.messageId = assistant.id
      if (job.sessionId === activeId.value) messages.value = mapDetailMessages(detail)
      void refreshSessions()
      void scrollToBottom()
    } catch (e) {
      console.warn('[gauss] 轮询查询失败：', e)
    }
  }, 5000)
  try {
    await solveStream(
      { sessionId: activeId.value, text: payload.text, image: payload.image, model: currentModel.value },
      (ev) => {
        if (ev.event === 'stage') {
          if (ev.data.stage === 'ocr' && ev.data.status === 'done') {
            job.ocrMarkdown = ev.data.markdown
          }
          if (ev.data.status === 'running') job.stageLabel = ev.data.label
        } else if (ev.event === 'delta') {
          job.text += ev.data.text
          void scrollToBottom()
        } else if (ev.event === 'tool') {
          job.tools = [...job.tools, { label: ev.data.label, summary: ev.data.summary }]
        } else if (ev.event === 'done') {
          // 解答已落库；消息列表由 finally 的服务端同步接管，
          // 这里只收尾注册表状态，避免与同步逻辑竞争出双气泡
          console.warn('[gauss] 收到 done 事件，解答完成')
          job.streaming = false
          job.model = ev.data.model
          job.reused = ev.data.reused
          job.kb_used = ev.data.kb_used
          job.kb_refs = ev.data.kb_refs
          job.messageId = ev.data.message_id ?? undefined
        } else if (ev.event === 'error') {
          job.error = ev.data.message
        }
      },
    )
  } catch (e) {
    job.error = e instanceof Error ? e.message : '请求失败'
  } finally {
    clearInterval(poll)
    job.streaming = false
    job.stageLabel = undefined
    // 流已结束：以服务端持久化数据为准刷新当前会话的消息列表，
    // 解答气泡（含讲题视频入口）只此一份，不会出现双气泡
    if (job.sessionId === activeId.value) {
      try {
        const detail = await getSession(job.sessionId)
        if (activeId.value === job.sessionId) {
          messages.value = mapDetailMessages(detail)
          // 复用与知识库标记只随 done 事件到达，落库消息没有该字段，完成后补标到对应消息
          const doneMsg = messages.value.find((m) => m.id === job.messageId)
          if (doneMsg && job.reused) doneMsg.reused = true
          if (doneMsg && job.kb_used) doneMsg.kbUsed = true
          if (doneMsg && job.kb_refs?.length) doneMsg.kbRefs = job.kb_refs
        }
      } catch {
        // 同步失败时兜底：用完成数据补一条，保证按钮可用
        if (job.messageId && !messages.value.some((m) => m.id === job.messageId)) {
          messages.value.push({
            role: 'assistant',
            text: job.text,
            id: job.messageId,
            reused: job.reused,
          })
        }
      }
    }
    void scrollToBottom()
    void refreshSessions()
  }
}

// ---------- 讲题视频：旁白+板书+图形的带语音讲解，生成幂等 ----------
// 阶段标签与后端 pipeline 的 stage 字段一一对应
const VIDEO_STAGE_LABELS: Record<string, string> = {
  storyboard: '编写分镜',
  audio: '逐段配音',
  render: '渲染画面',
  fallback: '保底渲染',
  subtitle: '烧录字幕',
}

function videoOf(msg: ChatMessage): VideoTask | undefined {
  return msg.id ? jobs.videos.get(msg.id) : undefined
}

function videoRunning(msg: ChatMessage): boolean {
  const task = videoOf(msg)
  return !!task && (task.status === 'pending' || task.status === 'running')
}

function videoStageLabel(task: VideoTask): string {
  return VIDEO_STAGE_LABELS[task.stage] ?? '排队'
}

// 成片播放器引用，供后续「点击重新播放」类交互使用
const lectureEls = new Map<number, HTMLVideoElement>()

function setLectureEl(id: number | undefined, el: unknown) {
  if (!id) return
  if (el) lectureEls.set(id, el as HTMLVideoElement)
  else lectureEls.delete(id)
}

// 讲解视频按钮：每条消息至多一版。已有成片时点击即重新播放；
// 没有成片（或上一版失败）时点击生成——重新生成必须先删除既有成片
async function makeVideo(msg: ChatMessage) {
  if (!msg.id || busy.value || videoRunning(msg)) return
  const existing = videoOf(msg)
  if (existing?.status === 'success') {
    lectureEls.get(msg.id)?.play().catch(() => {})
    return
  }
  try {
    const task = await requestVideo(msg.id)
    jobs.videos.set(msg.id, task)
    if (task.status === 'pending' || task.status === 'running') await pollVideo(task.id, msg.id)
  } catch (e) {
    msg.error = e instanceof Error ? e.message : '视频任务失败'
  }
}

// 轮询一个视频任务直到终态，状态持续写注册表，切会话不丢
async function pollVideo(videoId: number, messageId: number) {
  if (videoPolling.has(videoId)) return
  videoPolling.add(videoId)
  try {
    for (;;) {
      await new Promise((r) => setTimeout(r, 3000))
      const task = await fetchVideo(videoId)
      jobs.videos.set(messageId, task)
      if (task.status === 'success' || task.status === 'failed') return
    }
  } finally {
    videoPolling.delete(videoId)
  }
}

// 删除讲题视频任务及其成片
async function removeVideo(msg: ChatMessage) {
  const task = videoOf(msg)
  if (!msg.id || !task) return
  try {
    await deleteVideo(task.id)
  } catch (e) {
    msg.error = e instanceof Error ? e.message : '删除失败'
    return
  }
  jobs.videos.delete(msg.id)
}

// ---------- 知识库面板：上传、列表与解析状态轮询 ----------
const kbOpen = ref(false)
const kbDocs = ref<KbDocument[]>([])
const kbError = ref('')
const kbUploading = ref(false)
const kbFileInput = ref<HTMLInputElement | null>(null)
// 可选的识别页码范围（如 9-17）与文档类型（留空自动判断）
const kbPages = ref('')
const kbDocKind = ref('')
// 核对界面当前打开的文档 ID；ready 文档先进 reopen 再打开
const kbReviewId = ref('')
let kbTimer: number | undefined

const kbBusyStatuses = ['pending', 'parsing', 'indexing']

// 行内只放简短状态徽标；完整信息（错误、块数、配对）收进「详情」按钮
function kbStatusBadge(doc: KbDocument): string {
  if (doc.status === 'failed') return '失败'
  if (doc.status === 'parsing') return '识别中'
  if (doc.status === 'pending') return '排队中'
  if (doc.status === 'indexing') return '建索引中'
  if (doc.status === 'review') return '待核对'
  return '已入库'
}

function kbKindLabel(doc: KbDocument): string {
  return doc.doc_kind === 'paper' ? '试卷' : doc.doc_kind === 'answer' ? '答案解析' : '讲义资料'
}

function kbDetailText(doc: KbDocument): string {
  const parts = [kbKindLabel(doc), `${doc.chunk_count} 块`]
  if (doc.pages) parts.push(`${doc.pages} 页`)
  if (doc.answer_filename) parts.push(`已配对《${doc.answer_filename}》`)
  if (doc.status === 'failed') parts.unshift(doc.error || '处理失败')
  else parts.unshift(`状态：${kbStatusBadge(doc)}`)
  return parts.join(' · ')
}

async function refreshKb(): Promise<void> {
  try {
    kbDocs.value = await fetchKbDocuments()
  } catch (e) {
    kbError.value = e instanceof Error ? e.message : '获取知识库列表失败'
  }
}

function openKb(): void {
  kbOpen.value = true
  kbError.value = ''
  void refreshKb()
  window.clearInterval(kbTimer)
  kbTimer = window.setInterval(() => {
    // 有文档在处理中才轮询；全部稳定后停止
    if (kbDocs.value.some((d) => kbBusyStatuses.includes(d.status))) {
      void refreshKb()
    }
  }, 1500)
}

function closeKb(): void {
  kbOpen.value = false
  kbReviewId.value = ''
  kbPairingFor.value = ''
  kbDetailFor.value = ''
  window.clearInterval(kbTimer)
}

async function onKbUpload(event: Event): Promise<void> {
  const input = event.target as HTMLInputElement
  const files = Array.from(input.files ?? [])
  input.value = ''
  if (!files.length) return
  kbError.value = ''
  kbUploading.value = true
  try {
    for (const file of files) {
      await uploadKbDocument(file, kbPages.value.trim(), kbDocKind.value)
    }
    kbPages.value = ''
    kbDocKind.value = ''
    await refreshKb()
  } catch (e) {
    kbError.value = e instanceof Error ? e.message : '上传失败'
  } finally {
    kbUploading.value = false
  }
}

async function removeKbDoc(doc: KbDocument): Promise<void> {
  try {
    await deleteKbDocument(doc.id)
    await refreshKb()
  } catch (e) {
    kbError.value = e instanceof Error ? e.message : '删除失败'
  }
}

async function reviewKbDoc(doc: KbDocument): Promise<void> {
  kbError.value = ''
  try {
    if (doc.status === 'ready') {
      // 已入库文档回到待核对；再次确认时会重算向量
      await reopenKbDocument(doc.id)
      await refreshKb()
    }
    kbReviewId.value = doc.id
  } catch (e) {
    kbError.value = e instanceof Error ? e.message : '打开核对失败'
  }
}

function onReviewClosed(): void {
  kbReviewId.value = ''
  void refreshKb()
}

// 正在配对的行：试卷行配答案、答案行配试卷，按钮点击才出现选择框
const kbPairingFor = ref('')
const kbDetailFor = ref('')

function togglePairing(doc: KbDocument): void {
  kbPairingFor.value = kbPairingFor.value === doc.id ? '' : doc.id
  kbDetailFor.value = ''
}

// 可配对的答案文档与试卷：类型匹配且已入库
const kbAnswerOptions = computed(() =>
  kbDocs.value.filter((d) => d.doc_kind === 'answer' && d.status === 'ready'),
)
const kbPaperOptions = computed(() =>
  kbDocs.value.filter((d) => d.doc_kind === 'paper' && d.status === 'ready'),
)
// 答案行的当前配对：哪份试卷引用了这份答案
function paperPairedWith(answerId: string): KbDocument | undefined {
  return kbDocs.value.find((d) => d.answer_doc_id === answerId)
}

async function changeKbAnswer(doc: KbDocument, event: Event): Promise<void> {
  const value = (event.target as HTMLSelectElement).value || null
  kbError.value = ''
  kbPairingFor.value = ''
  try {
    if (doc.doc_kind === 'paper') {
      // 试卷行：直接设置该试卷配对的答案
      await setKbAnswer(doc.id, value)
    } else {
      // 答案行：value 是要配对的试卷 ID；换绑时先解除旧试卷的配对
      const previous = paperPairedWith(doc.id)
      if (!value && previous) {
        await setKbAnswer(previous.id, null)
      } else if (value && previous && previous.id !== value) {
        await setKbAnswer(previous.id, null)
        await setKbAnswer(value, doc.id)
      } else if (value) {
        await setKbAnswer(value, doc.id)
      }
    }
    await refreshKb()
  } catch (e) {
    kbError.value = e instanceof Error ? e.message : '配对失败'
  }
}

onUnmounted(() => window.clearInterval(kbTimer))
</script>

<template>
  <main class="chat-shell">
    <aside class="sidebar">
      <div class="brand">
        <h1 class="brand-title">Gauss</h1>
        <p class="brand-sub">中学数学题智能解答助手</p>
      </div>
      <button type="button" class="new-btn" @click="newSession">＋ 新会话</button>
      <button type="button" class="new-btn" @click="openKb">知识库</button>
      <ul class="session-list">
        <li v-if="!sessions.length" class="session-empty">暂无会话</li>
        <li
          v-for="s in sessions"
          :key="s.id"
          :class="{ active: s.id === activeId }"
          @click="openSession(s.id)"
        >
          <span class="title">{{ s.title || '未命名会话' }}</span>
          <DotsMenu item-label="删除会话" title="会话操作" @action="removeSession(s.id)" />
        </li>
      </ul>
    </aside>

    <div v-if="kbOpen" class="kb-overlay" @click.self="closeKb">
      <div class="kb-panel">
        <div class="kb-head">
          <h2>知识库</h2>
          <div class="kb-actions">
            <input
              ref="kbFileInput"
              type="file"
              multiple
              accept=".pdf,.png,.jpg,.jpeg,.txt,.md"
              hidden
              @change="onKbUpload"
            />
            <button type="button" class="speech-btn" :disabled="kbUploading" @click="kbFileInput?.click()">
              {{ kbUploading ? '上传中……' : '上传文档' }}
            </button>
            <button type="button" class="speech-btn" @click="closeKb">关闭</button>
          </div>
        </div>
        <p class="kb-hint">支持 PDF、图片与 TXT/Markdown；单文件不超过 20MB，PDF 不超过 30 页。上传后先核对识别文本，确认入库才会参与解题检索；试卷可配对答案解析，命中试卷题时按题号带出解析。</p>
        <p v-if="kbError" class="error">{{ kbError }}</p>
        <div class="kb-upload-row">
          <label class="kb-pages-label">识别页码范围（可选，如 9-17）</label>
          <input v-model="kbPages" class="kb-pages-input" placeholder="全部页" />
          <label class="kb-pages-label">文档类型</label>
          <select v-model="kbDocKind" class="kb-pages-input">
            <option value="">自动判断</option>
            <option value="paper">试卷</option>
            <option value="answer">答案解析</option>
            <option value="notes">讲义资料</option>
          </select>
        </div>
        <ul class="kb-list">
          <li v-for="d in kbDocs" :key="d.id" :class="{ expanded: kbDetailFor === d.id || kbPairingFor === d.id }">
            <span class="kb-name" :title="d.filename">{{ d.filename }}</span>
            <span class="kb-status" :class="{ failed: d.status === 'failed' }">{{ kbStatusBadge(d) }}</span>
            <button type="button" class="speech-btn" @click="kbDetailFor = kbDetailFor === d.id ? '' : d.id; kbPairingFor = ''">
              详情
            </button>
            <button
              v-if="d.status === 'review' || d.status === 'ready'"
              type="button"
              class="speech-btn"
              @click="reviewKbDoc(d)"
            >
              {{ d.status === 'ready' ? '重新核对' : '核对' }}
            </button>
            <button
              v-if="(d.doc_kind === 'paper' || d.doc_kind === 'answer') && d.status === 'ready'"
              type="button"
              class="speech-btn"
              @click="togglePairing(d)"
            >
              {{ d.doc_kind === 'paper' ? '配对答案' : '配对试卷' }}
            </button>
            <button type="button" class="speech-btn" @click="removeKbDoc(d)">删除</button>
            <div v-if="kbDetailFor === d.id" class="kb-detail-line">{{ kbDetailText(d) }}</div>
            <div v-if="kbPairingFor === d.id" class="kb-pairing-line">
              <template v-if="d.doc_kind === 'paper'">
                <label>选择答案文档：</label>
                <select class="kb-answer-select" :value="d.answer_doc_id ?? ''" @change="changeKbAnswer(d, $event)">
                  <option value="">不配对</option>
                  <option v-for="a in kbAnswerOptions" :key="a.id" :value="a.id">{{ a.filename }}</option>
                </select>
              </template>
              <template v-else>
                <label>选择要配对的试卷：</label>
                <select class="kb-answer-select" :value="paperPairedWith(d.id)?.id ?? ''" @change="changeKbAnswer(d, $event)">
                  <option value="">不配对</option>
                  <option v-for="p in kbPaperOptions" :key="p.id" :value="p.id">{{ p.filename }}</option>
                </select>
              </template>
            </div>
          </li>
        </ul>
        <p v-if="!kbDocs.length" class="kb-empty">还没有文档，上传后先核对再入库，解题时会自动检索并引用相关内容。</p>
      </div>
    </div>

    <KbReview v-if="kbReviewId" :doc-id="kbReviewId" @close="onReviewClosed" />

    <section class="chat">
      <section ref="listEl" class="messages">
        <div v-if="!messages.length && !activeSolveJob" class="empty">
          <p>上传题目图片、粘贴屏幕截图，或直接输入文字。</p>
          <p>解答包含思路、步骤与答案，公式自动排版，支持继续追问。</p>
        </div>

        <div v-for="(msg, i) in messages" :key="i" class="msg" :class="msg.role">
          <img v-if="msg.imageUrl" :src="msg.imageUrl" class="msg-image" alt="题目图片" />
          <div v-if="msg.role === 'user' && msg.text" class="bubble user-bubble">{{ msg.text }}</div>
          <div v-else-if="msg.role === 'assistant'" class="bubble assistant-bubble">
            <MdRender v-if="msg.text" :source="msg.text" />
            <p v-if="msg.reused" class="reused-tag">♻ 已复用题库解答</p>
            <p v-if="msg.kbRefs?.length" class="reused-tag kb-tag">
              📚 参考：{{ msg.kbRefs.map((r) => `${r.document} ${r.locator}`.trim()).join('；') }}
            </p>
            <p v-else-if="msg.kbUsed" class="reused-tag kb-tag">📚 已参考知识库</p>


            <div v-if="msg.id && msg.text" class="anim-row">
              <!-- 按钮常驻：无成片时点击生成，有成片时点击重新播放 -->
              <button
                type="button"
                class="speech-btn"
                :disabled="busy || videoRunning(msg)"
                @click="makeVideo(msg)"
              >
                {{ videoRunning(msg) ? `生成中（${videoStageLabel(videoOf(msg)!)}）……` : '视频讲解' }}
              </button>
              <p
                v-if="videoOf(msg)?.status === 'pending' || videoOf(msg)?.status === 'running'"
                class="stage"
              >
                讲解视频生成中：{{ videoStageLabel(videoOf(msg)!) }}……
              </p>
              <template v-if="videoOf(msg)?.status === 'success'">
                <p class="anim-caption">视频讲解（带语音与字幕，删除后可重新生成）</p>
                <div class="anim-block">
                  <video
                    :src="videoOf(msg)!.video_url"
                    controls
                    class="anim-video lecture-video"
                    :ref="(el) => setLectureEl(msg.id, el)"
                  ></video>
                  <DotsMenu item-label="删除该视频" title="讲解视频操作" @action="removeVideo(msg)" />
                </div>
              </template>
              <p v-if="videoOf(msg)?.status === 'failed'" class="anim-error">
                {{ videoOf(msg)!.error }}
              </p>
            </div>
            <p v-if="msg.error" class="error">{{ msg.error }}</p>
          </div>
        </div>

        <div v-if="activeSolveJob" class="msg assistant">
          <div class="bubble assistant-bubble">
            <p v-if="activeSolveJob.stageLabel" class="stage">{{ activeSolveJob.stageLabel }}……</p>
            <details v-if="activeSolveJob.ocrMarkdown" class="ocr">
              <summary>题目识别文本</summary>
              <div class="ocr-body">
                <MdRender :source="activeSolveJob.ocrMarkdown" />
              </div>
            </details>
            <ul v-if="activeSolveJob.tools.length" class="tools">
              <li v-for="(t, j) in activeSolveJob.tools" :key="j">
                {{ t.label }} · {{ t.summary }}
              </li>
            </ul>
            <p v-if="activeSolveJob.error" class="error">{{ activeSolveJob.error }}</p>
            <p v-if="activeSolveJob.reused" class="reused-tag">♻ 已复用题库解答</p>
            <p v-if="activeSolveJob.kb_refs?.length" class="reused-tag kb-tag">
              📚 参考：{{ activeSolveJob.kb_refs.map((r) => `${r.document} ${r.locator}`.trim()).join('；') }}
            </p>
            <p v-else-if="activeSolveJob.kb_used" class="reused-tag kb-tag">📚 已参考知识库</p>
            <MdRender
              v-if="activeSolveJob.text"
              :source="activeSolveJob.streaming ? activeSolveJob.text + ' ▍' : activeSolveJob.text"
            />
          </div>
        </div>
      </section>

      <ChatInput
        v-model:model="currentModel"
        :busy="busy"
        :models="models"
        :models-hint="modelsHint"
        @send="onSend"
      />
    </section>
  </main>
</template>

<style scoped>
.chat-shell {
  flex: 1;
  display: flex;
  min-height: 0;
}

.sidebar {
  width: 320px;
  flex-shrink: 0;
  display: flex;
  flex-direction: column;
  border-right: 1px solid var(--color-border);
  padding: 0.9rem 0.6rem 0.6rem;
  margin-right: 1.2rem;
}

.brand {
  padding: 0 0.4rem 0.7rem;
  margin-bottom: 0.7rem;
  border-bottom: 1px solid var(--color-border);
}

.brand-title {
  margin: 0;
  font-size: 1.35rem;
  font-weight: 700;
  letter-spacing: 0.02em;
  color: var(--color-heading);
}

.brand-sub {
  margin: 0.15rem 0 0;
  font-size: 0.8rem;
  opacity: 0.7;
}

.new-btn {
  border: 1px solid var(--color-border);
  background: var(--color-background-soft);
  color: var(--color-text);
  border-radius: 8px;
  padding: 0.45rem;
  cursor: pointer;
  margin-bottom: 0.6rem;
}

.new-btn:hover {
  border-color: #3b82f6;
}

.session-list {
  list-style: none;
  margin: 0;
  padding: 0;
  overflow-y: auto;
}

.session-list li {
  display: flex;
  align-items: center;
  gap: 0.4rem;
  padding: 0.45rem 0.5rem 0.45rem 0.6rem;
  border-radius: 8px;
  cursor: pointer;
  font-size: 0.88rem;
}

.session-list li:hover {
  background: var(--color-background-mute);
}

.session-list li.active {
  background: #e3effd;
}

.session-list .title {
  flex: 1;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.del-btn {
  border: none;
  background: transparent;
  color: var(--color-text);
  opacity: 0.45;
  border-radius: 6px;
  padding: 0.1rem 0.35rem;
  cursor: pointer;
  font-size: 0.8rem;
  flex-shrink: 0;
}

.del-btn:hover {
  opacity: 1;
  color: #c0392b;
  background: rgba(192, 57, 43, 0.08);
}

.session-empty {
  padding: 0.45rem 0.6rem;
  font-size: 0.85rem;
  opacity: 0.5;
  text-align: center;
}

.chat {
  flex: 1;
  display: flex;
  flex-direction: column;
  min-height: 0;
  min-width: 0;
  padding-bottom: 1rem;
}

.messages {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 1rem 0.2rem;
}

.empty {
  height: 100%;
  display: flex;
  flex-direction: column;
  justify-content: center;
  align-items: center;
  gap: 0.4rem;
  color: var(--color-text);
  opacity: 0.6;
}

.msg {
  display: flex;
  flex-direction: column;
  margin-bottom: 1rem;
}

.msg.user {
  align-items: flex-end;
}

.msg.assistant {
  align-items: flex-start;
}

.msg-image {
  max-width: min(24rem, 90%);
  max-height: 18rem;
  border-radius: 10px;
  border: 1px solid var(--color-border);
  margin-bottom: 0.35rem;
}

.bubble {
  border-radius: 12px;
  padding: 0.65rem 0.95rem;
  max-width: min(60rem, 100%);
}

.user-bubble {
  background: #e3effd;
  white-space: pre-wrap;
}

.assistant-bubble {
  background: var(--color-background-soft);
  border: 1px solid var(--color-border);
  width: 100%;
}

.stage {
  color: #3b82f6;
  font-size: 0.88rem;
  margin: 0 0 0.3rem;
}

.ocr {
  margin-bottom: 0.5rem;
  font-size: 0.85rem;
}

.ocr summary {
  cursor: pointer;
  opacity: 0.65;
}

.ocr-body {
  margin-top: 0.35rem;
  border: 1px dashed var(--color-border);
  border-radius: 8px;
  padding: 0.5rem 0.75rem;
  max-height: 40vh;
  overflow: auto;
}

.tools {
  list-style: none;
  margin: 0 0 0.4rem;
  padding: 0;
  font-size: 0.8rem;
  opacity: 0.65;
}

.tools li {
  padding: 0.1rem 0;
}

.tools li::before {
  content: '⚙ ';
}

.assistant-bubble :deep(h2) {
  font-size: 1.12rem;
  font-weight: 700;
  color: var(--color-heading);
  margin: 0.8rem 0 0.4rem;
  padding-bottom: 0.2rem;
  border-bottom: 1px dashed var(--color-border);
}

.reused-tag {
  margin: 0 0 0.3rem;
  font-size: 0.8rem;
  color: #1a7f4b;
}

.speech-btn {
  border: 1px solid var(--color-border);
  background: #e7edf6;
  color: var(--color-text);
  border-radius: 8px;
  padding: 0.25rem 0.7rem;
  cursor: pointer;
  font-size: 0.85rem;
}

.speech-btn:disabled {
  opacity: 0.5;
  cursor: wait;
}

.anim-row {
  margin-top: 0.6rem;
  display: flex;
  align-items: center;
  gap: 0.8rem;
  flex-wrap: wrap;
}

/* 视频占满回答框内的一行，⋯ 菜单钉在视频右侧底对齐，不会飘走 */
.anim-block {
  display: flex;
  align-items: flex-end;
  gap: 0.4rem;
  width: 100%;
}

.anim-caption {
  margin: 0.3rem 0 0.15rem;
  font-size: 0.8rem;
  opacity: 0.6;
}

.anim-error {
  color: #c0392b;
  font-size: 0.8rem;
  opacity: 0.85;
  margin: 0.2rem 0;
  word-break: break-all;
}

.anim-video {
  width: min(32rem, 100%);
  border-radius: 10px;
  border: 1px solid var(--color-border);
  margin-bottom: 0;
}

/* 讲解视频 16:9 成片：撑满回答框内的宽度，只给右侧 ⋯ 菜单让位 */
.lecture-video {
  flex: 1 1 0;
  min-width: 0;
}

.error {
  color: #c0392b;
  margin: 0.2rem 0;
  font-size: 0.9rem;
}

@media (max-width: 760px) {
  .sidebar {
    display: none;
  }
}

/* ---------- 知识库面板 ---------- */
.kb-overlay {
  position: fixed;
  inset: 0;
  background: rgba(15, 23, 42, 0.4);
  display: flex;
  align-items: center;
  justify-content: center;
  z-index: 50;
}
.kb-panel {
  width: min(60rem, 94vw);
  max-height: 88vh;
  overflow: auto;
  background: #fff;
  border-radius: 14px;
  padding: 1.2rem 1.6rem;
  box-shadow: 0 18px 50px rgba(15, 23, 42, 0.25);
}
.kb-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
}
.kb-head h2 {
  font-size: 1.15rem;
  color: #2c3e50;
}
.kb-actions {
  display: flex;
  gap: 0.5rem;
}
.kb-hint {
  font-size: 0.82rem;
  color: #7a8699;
  margin: 0.6rem 0;
}
.kb-list {
  list-style: none;
  margin: 0;
  padding: 0;
}
.kb-list li {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 0.6rem;
  padding: 0.45rem 0.3rem;
  border-bottom: 1px dashed #e3e9f2;
}
.kb-name {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.kb-status {
  font-size: 0.82rem;
  color: #5b8a3c;
}
.kb-status.failed {
  color: #b03a3a;
}
.kb-empty {
  font-size: 0.85rem;
  color: #9aa5b5;
}
.kb-tag {
  color: #7a5aa0;
}
.kb-upload-row {
  display: flex;
  align-items: center;
  gap: 0.6rem;
  margin: 0.2rem 0 0.4rem;
}
.kb-pages-label {
  font-size: 0.82rem;
  color: #7a8699;
}
.kb-pages-input {
  width: 8rem;
  border: 1px solid #d4dbe6;
  border-radius: 8px;
  padding: 0.3rem 0.6rem;
  font-size: 0.85rem;
}
.kb-answer-select {
  max-width: 16rem;
  font-size: 0.82rem;
  border: 1px solid #d4dbe6;
  border-radius: 8px;
  padding: 0.25rem 0.4rem;
  background: transparent;
}
.kb-detail-line,
.kb-pairing-line {
  /* 展开行保持原有设计：占满一整行放在主行下方，内容靠右对齐 */
  width: 100%;
  justify-content: flex-end;
  font-size: 0.82rem;
  color: #5b6b82;
  padding: 0.35rem 0.5rem;
  display: flex;
  align-items: center;
  gap: 0.5rem;
  flex-wrap: wrap;
  background: rgba(74, 108, 247, 0.06);
  border-radius: 8px;
}
.kb-list li.expanded {
  background: rgba(74, 108, 247, 0.05);
  border-radius: 8px;
}
</style>
