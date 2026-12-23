<script setup lang="ts">
// 聊天主页面：会话侧栏（可删除）、消息流、多版本语音/动画与模型选择。
// 生成类任务（解题流/语音/动画）的进行时状态在 jobs 注册表里，
// 按会话与消息 ID 键控：切换会话重建消息列表后状态不丢，任务在后端
// 继续跑，切回来能看到进行中或已完成的结果。语音与动画是多版本
// 模型：每次生成新增一版，历史版本折叠可回看，可单独删除。
import { computed, nextTick, onMounted, onUnmounted, reactive, ref } from 'vue'
import ChatInput from '@/components/ChatInput.vue'
import DotsMenu from '@/components/DotsMenu.vue'
import MdRender from '@/components/MdRender.vue'
import {
  createSession,
  deleteKbDocument,
  deleteSession as deleteSessionApi,
  deleteTask,
  fetchKbDocuments,
  fetchModels,
  fetchTask,
  getSession,
  listSessions,
  requestAnimation,
  requestSpeech,
  solveStream,
  uploadKbDocument,
  type AnimTask,
  type KbDocument,
  type ModelInfo,
  type SessionInfo,
  type SpeechVersion,
} from '@/api'
import { jobs, pollingTasks, type SolveJob } from '@/jobs'
import type { ChatSendPayload } from '@/types'

interface ChatMessage {
  role: 'user' | 'assistant'
  text: string
  id?: number
  imageUrl?: string
  reused?: boolean
  kbUsed?: boolean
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
  // 刷新恢复：把服务端记录的语音版本与动画任务灌回注册表，
  // 未完成的动画任务继续轮询，进度不因刷新丢失
  for (const m of detail.messages) {
    if (m.role !== 'assistant' || !m.id) continue
    if (m.speeches?.length) jobs.speechVersions.set(m.id, m.speeches)
    if (m.tasks?.length) {
      const ids: number[] = []
      for (const t of m.tasks) {
        jobs.anims.set(t.id, t)
        ids.push(t.id)
        if (t.status === 'pending' || t.status === 'rendering') void pollTask(t.id)
      }
      jobs.animTasksByMessage.set(m.id, ids)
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
  if (!window.confirm('确定删除该会话？消息、语音与动画将一并清除。')) return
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
    // 解答气泡（含语音讲解/动画演示按钮）只此一份，不会出现双气泡
    if (job.sessionId === activeId.value) {
      try {
        const detail = await getSession(job.sessionId)
        if (activeId.value === job.sessionId) {
          messages.value = mapDetailMessages(detail)
          // 复用标记只随 done 事件到达，落库消息没有该字段，完成后补标到对应消息
          const doneMsg = messages.value.find((m) => m.id === job.messageId)
          if (doneMsg && job.reused) doneMsg.reused = true
          if (doneMsg && job.kb_used) doneMsg.kbUsed = true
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

function speechVersionsOf(msg: ChatMessage): SpeechVersion[] {
  return msg.id ? (jobs.speechVersions.get(msg.id) ?? []) : []
}

function speechBusyOf(msg: ChatMessage): boolean {
  return msg.id ? (jobs.speechBusy.get(msg.id) ?? false) : false
}

// 每条解答至多一版语音的播放器引用
const speechEls = new Map<number, HTMLAudioElement>()

function setSpeechEl(id: number | undefined, el: unknown) {
  if (!id) return
  if (el) speechEls.set(id, el as HTMLAudioElement)
  else speechEls.delete(id)
}

// 语音讲解：未生成则生成并自动播放；已生成则直接播放
async function speak(msg: ChatMessage) {
  if (!msg.id || busy.value || speechBusyOf(msg)) return
  if (speechVersionsOf(msg).length) {
    speechEls.get(msg.id)?.play().catch(() => {})
    return
  }
  jobs.speechBusy.set(msg.id, true)
  jobs.speechErrors.delete(msg.id)
  try {
    const { versions } = await requestSpeech(msg.id)
    jobs.speechVersions.set(msg.id, versions)
    await nextTick()
    speechEls.get(msg.id)?.play().catch(() => {})
  } catch (e) {
    jobs.speechErrors.set(msg.id, e instanceof Error ? e.message : '语音生成失败')
  } finally {
    jobs.speechBusy.set(msg.id, false)
  }
}

function animTasksOf(msg: ChatMessage): AnimTask[] {
  if (!msg.id) return []
  return (jobs.animTasksByMessage.get(msg.id) ?? []).map((tid) => jobs.anims.get(tid)!).filter(Boolean)
}

// 展开中的是最新一版；折叠的历史版按生成顺序编为 历史动画1..N-1
function animTotal(msg: ChatMessage): number {
  return animTasksOf(msg).length
}

function hasAnimSuccess(msg: ChatMessage): boolean {
  return animTasksOf(msg).some((t) => t.status === 'success')
}

// 最新一版成片的播放器引用，「动画演示」按钮点击即播放
const videoEls = new Map<number, HTMLVideoElement>()

function setVideoEl(id: number | undefined, el: unknown) {
  if (!id) return
  if (el) videoEls.set(id, el as HTMLVideoElement)
  else videoEls.delete(id)
}

function playLatestAnim(msg: ChatMessage) {
  if (!msg.id) return
  videoEls.get(msg.id)?.play().catch(() => {})
}

function animRendering(msg: ChatMessage): AnimTask | undefined {
  return animTasksOf(msg).find((t) => t.status === 'pending' || t.status === 'rendering')
}

function animAttempt(msg: ChatMessage): number {
  return animRendering(msg)?.attempt ?? 0
}

// 创建一次全新的动画渲染任务并轮询到终态；轮询写注册表，切会话不丢
async function animate(msg: ChatMessage) {
  if (!msg.id || busy.value) return
  if (animRendering(msg)) return
  try {
    const { task_id } = await requestAnimation(msg.id)
    jobs.animTasksByMessage.set(msg.id, [
      task_id,
      ...(jobs.animTasksByMessage.get(msg.id) ?? []),
    ])
    jobs.anims.set(task_id, await fetchTask(task_id))
    await pollTask(task_id)
  } catch (e) {
    msg.error = e instanceof Error ? e.message : '动画任务失败'
  }
}

// 轮询一个动画任务直到终态，状态持续写注册表；多处触发共用且去重
async function pollTask(taskId: number) {
  if (pollingTasks.has(taskId)) return
  pollingTasks.add(taskId)
  try {
    for (;;) {
      await new Promise((r) => setTimeout(r, 2500))
      const task = await fetchTask(taskId)
      jobs.anims.set(taskId, task)
      if (task.status === 'success' || task.status === 'failed') return
    }
  } finally {
    pollingTasks.delete(taskId)
  }
}

// 删除一次动画任务及其成片
async function removeAnim(msg: ChatMessage, task: AnimTask) {
  if (!msg.id) return
  try {
    await deleteTask(task.id)
  } catch (e) {
    msg.error = e instanceof Error ? e.message : '删除失败'
    return
  }
  const ids = (jobs.animTasksByMessage.get(msg.id) ?? []).filter((tid) => tid !== task.id)
  jobs.animTasksByMessage.set(msg.id, ids)
  jobs.anims.delete(task.id)
}

// ---------- 知识库面板：上传、列表与解析状态轮询 ----------
const kbOpen = ref(false)
const kbDocs = ref<KbDocument[]>([])
const kbError = ref('')
const kbUploading = ref(false)
const kbFileInput = ref<HTMLInputElement | null>(null)
let kbTimer: number | undefined

function kbStatusText(doc: KbDocument): string {
  if (doc.status === 'failed') return doc.error ? `解析失败：${doc.error}` : '解析失败'
  if (doc.status === 'parsing') return '解析中……'
  if (doc.status === 'pending') return '排队中……'
  return `已就绪 · ${doc.chunk_count} 块`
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
    // 有文档在解析才轮询；全部就绪后停止
    if (kbDocs.value.some((d) => d.status === 'pending' || d.status === 'parsing')) {
      void refreshKb()
    }
  }, 1500)
}

function closeKb(): void {
  kbOpen.value = false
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
      await uploadKbDocument(file)
    }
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

onUnmounted(() => window.clearInterval(kbTimer))
</script>

<template>
  <main class="chat-shell">
    <aside class="sidebar">
      <div class="brand">
        <h1 class="brand-title">Gauss</h1>
        <p class="brand-sub">中学数学题解答助手</p>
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
        <p class="kb-hint">支持 PDF、图片与 TXT/Markdown；单文件不超过 20MB，PDF 不超过 30 页。解析完成后，解题时会自动检索并引用相关内容。</p>
        <p v-if="kbError" class="error">{{ kbError }}</p>
        <ul class="kb-list">
          <li v-for="d in kbDocs" :key="d.id">
            <span class="kb-name" :title="d.filename">{{ d.filename }}</span>
            <span class="kb-status" :class="{ failed: d.status === 'failed' }">{{ kbStatusText(d) }}</span>
            <button type="button" class="speech-btn" @click="removeKbDoc(d)">删除</button>
          </li>
        </ul>
        <p v-if="!kbDocs.length" class="kb-empty">还没有文档，上传后解题时会自动检索并引用相关内容。</p>
      </div>
    </div>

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
            <p v-if="msg.kbUsed" class="reused-tag kb-tag">📚 已参考知识库</p>

            <div v-if="msg.id && msg.text" class="speech-row">
              <button
                type="button"
                class="speech-btn"
                :disabled="speechBusyOf(msg) || busy"
                @click="speak(msg)"
              >
                {{ speechBusyOf(msg) ? '生成语音中……' : '语音讲解' }}
              </button>
              <p v-if="jobs.speechErrors.get(msg.id)" class="error">
                {{ jobs.speechErrors.get(msg.id) }}
              </p>
              <audio
                v-if="speechVersionsOf(msg).length"
                :src="speechVersionsOf(msg)[0]!.url"
                controls
                class="speech-audio"
                :ref="(el) => setSpeechEl(msg.id, el)"
              />
            </div>

            <div v-if="msg.id && msg.text" class="anim-row">
              <button
                v-if="!hasAnimSuccess(msg)"
                type="button"
                class="speech-btn"
                :disabled="busy || !!animRendering(msg)"
                @click="animate(msg)"
              >
                {{
                  animRendering(msg)
                    ? `渲染中（第 ${animAttempt(msg)} 次尝试）……`
                    : '动画演示'
                }}
              </button>
              <template v-else>
                <button type="button" class="speech-btn anim-play-btn" @click="playLatestAnim(msg)">
                  动画演示
                </button>
                <button
                  type="button"
                  class="speech-btn"
                  :disabled="busy || !!animRendering(msg)"
                  @click="animate(msg)"
                >
                  {{
                    animRendering(msg)
                      ? `渲染中（第 ${animAttempt(msg)} 次尝试）……`
                      : '重新生成演示动画'
                  }}
                </button>
              </template>
            </div>
            <template v-for="(t, j) in animTasksOf(msg)" :key="t.id">
              <details v-if="j > 0" class="old-anim">
                <summary>历史动画{{ j }}</summary>
                <div class="old-anim-body">
                  <div class="anim-block">
                    <video v-if="t.video_url" :src="t.video_url" controls class="anim-video"></video>
                    <DotsMenu item-label="删除该动画" title="动画操作" @action="removeAnim(msg, t)" />
                  </div>
                </div>
              </details>
              <template v-else>
                <p v-if="t.status === 'pending' || t.status === 'rendering'" class="stage">
                  渲染中（第 {{ animAttempt(msg) }} 次尝试）……
                </p>
                <p v-if="t.status === 'failed'" class="anim-error">{{ t.error }}</p>
                <div v-if="t.video_url" class="anim-current">
                  <p class="anim-caption">动画{{ animTotal(msg) }}</p>
                  <div class="anim-block">
                    <video
                      :src="t.video_url"
                      controls
                      class="anim-video"
                      :ref="(el) => setVideoEl(msg.id, el)"
                    ></video>
                    <DotsMenu item-label="删除该动画" title="动画操作" @action="removeAnim(msg, t)" />
                  </div>
                </div>
              </template>
            </template>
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
            <p v-if="activeSolveJob.kb_used" class="reused-tag kb-tag">📚 已参考知识库</p>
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

.speech-row {
  margin-top: 0.5rem;
  display: flex;
  flex-direction: column;
  gap: 0.45rem;
}

.speech-row > .speech-btn {
  align-self: flex-start;
}

.version-row {
  display: flex;
  align-items: center;
  gap: 0.5rem;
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

.speech-audio {
  height: 2rem;
  flex: 1;
  min-width: 0;
}

.anim-row {
  margin-top: 0.6rem;
  display: flex;
  align-items: center;
  gap: 0.8rem;
  flex-wrap: wrap;
}

.old-anim {
  margin-bottom: 0.4rem;
  font-size: 0.85rem;
}

.old-anim summary {
  cursor: pointer;
  opacity: 0.65;
}

.old-anim-body {
  margin-top: 0.4rem;
}

/* 视频与 ⋯ 菜单同一行底对齐：菜单物理上钉在视频右侧，不会飘走 */
.anim-block {
  display: inline-flex;
  align-items: flex-end;
  gap: 0.4rem;
  max-width: 100%;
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
  width: min(46rem, 92vw);
  max-height: 80vh;
  overflow: auto;
  background: #fff;
  border-radius: 14px;
  padding: 1.2rem 1.4rem;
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
  gap: 0.6rem;
  padding: 0.45rem 0;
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
</style>
