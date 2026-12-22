<script setup lang="ts">
// 聊天主页面：会话侧栏、消息流、工具调用轨迹与模型选择。
// 生成类任务（解题流/语音/动画）的进行时状态在 jobs 注册表里，
// 按会话与消息 ID 键控：切换会话重建消息列表后状态不丢，任务在后端
// 继续跑，切回来能看到进行中或已完成的结果。
import { computed, nextTick, onMounted, ref } from 'vue'
import ChatInput from '@/components/ChatInput.vue'
import MdRender from '@/components/MdRender.vue'
import {
  createSession,
  fetchModels,
  fetchTask,
  getSession,
  listSessions,
  requestAnimation,
  requestSpeech,
  solveStream,
  type AnimTask,
  type ModelInfo,
  type SessionInfo,
} from '@/api'
import { jobs, type SolveJob } from '@/jobs'
import type { ChatSendPayload } from '@/types'

interface ChatMessage {
  role: 'user' | 'assistant'
  text: string
  id?: number
  imageUrl?: string
  model?: string
  reused?: boolean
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

// 输入框内模型选择旁的小字提示：清单失败或全缺密钥时给出
const modelsHint = computed(() => {
  if (modelsError.value) return '清单获取失败'
  if (noModelAvailable.value) return '所有模型均缺密钥'
  return ''
})

// 当前会话进行中的解题流；完成后若已出现在消息列表里则不再渲染
const activeSolveJob = computed<SolveJob | null>(() => {
  const job = jobs.solves.get(activeId.value)
  if (!job) return null
  if (!job.streaming && job.messageId && messages.value.some((m) => m.id === job.messageId)) {
    return null
  }
  return job
})

// 输入框忙闲按会话判定：A 会话生成中不影响 B 会话提问
const busy = computed(() => jobs.solves.get(activeId.value)?.streaming ?? false)

onMounted(async () => {
  try {
    const result = await fetchModels()
    models.value = result.models
    modelsError.value = false
    // 默认模型缺密钥时落到第一个可用模型，避免一上来就发出必失败的请求
    const def = result.models.find((m) => m.alias === result.default)
    currentModel.value = def?.available
      ? result.default
      : (result.models.find((m) => m.available)?.alias ?? result.default)
  } catch {
    // 清单拿不到时仍可对话：空模型名走后端默认模型
    modelsError.value = true
  }
  await refreshSessions()
  const saved = localStorage.getItem(ACTIVE_KEY)
  if (saved && sessions.value.some((s) => s.id === saved)) {
    try {
      await openSession(saved)
    } catch {
      // 本地记录的会话可能已不存在，清掉陈旧记录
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

async function openSession(id: string) {
  const detail = await getSession(id)
  activeId.value = id
  localStorage.setItem(ACTIVE_KEY, id)
  messages.value = detail.messages.map((m) => ({
    role: m.role,
    text: m.content,
    id: m.id,
    imageUrl: m.image_url || undefined,
    model: m.model || undefined,
  }))
  // 刷新恢复：把服务端记录的语音与动画状态灌回注册表，
  // 未完成的动画任务继续轮询，进度不因刷新丢失
  for (const m of detail.messages) {
    if (m.role !== 'assistant' || !m.id) continue
    if (m.speech_url) jobs.speech.set(m.id, { loading: false, url: m.speech_url })
    if (m.latest_task) {
      jobs.anims.set(m.latest_task.id, m.latest_task)
      jobs.animByMessage.set(m.id, m.latest_task.id)
      if (m.latest_task.status === 'pending' || m.latest_task.status === 'rendering') {
        void pollTask(m.latest_task.id)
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

// 只在贴近底部时自动跟随滚动，避免打断用户回看
async function scrollToBottom(force = false) {
  const el = listEl.value
  if (!el) return
  const nearBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 140
  if (!force && !nearBottom) return
  await nextTick()
  el.scrollTop = el.scrollHeight
}

async function onSend(payload: ChatSendPayload) {
  // 首条消息时才真正创建会话，空会话不落库
  if (!activeId.value) activeId.value = (await createSession()).id
  localStorage.setItem(ACTIVE_KEY, activeId.value)
  messages.value.push({
    role: 'user',
    text: payload.text,
    imageUrl: payload.imageUrl || undefined,
  })
  // 解题流注册到全局注册表：键是会话 ID，切会话再切回来状态仍在
  const job: SolveJob = {
    sessionId: activeId.value,
    userText: payload.text,
    userImageUrl: payload.imageUrl || undefined,
    text: '',
    tools: [],
    streaming: true,
    stageLabel: payload.image ? '图片识别中' : '模型求解中',
  }
  jobs.solves.set(activeId.value, job)
  await scrollToBottom(true)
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
          job.streaming = false
          job.model = ev.data.model
          job.reused = ev.data.reused
          job.messageId = ev.data.message_id ?? undefined
          // 解答此刻已在服务端落库；若用户还在本会话，直接并入消息
          // 列表，语音讲解/动画演示按钮随即出现（虚拟气泡自动隐去）。
          // 切在别的会话时不动列表，切回来由会话加载拿到持久化消息。
          if (job.sessionId === activeId.value && job.messageId) {
            messages.value.push({
              role: 'assistant',
              text: job.text,
              id: job.messageId,
              model: job.model,
              reused: job.reused,
            })
          }
        } else if (ev.event === 'error') {
          job.error = ev.data.message
        }
      },
    )
  } catch (e) {
    job.error = e instanceof Error ? e.message : '请求失败'
  } finally {
    job.streaming = false
    job.stageLabel = undefined
    void scrollToBottom()
    void refreshSessions()
  }
}

function speechOf(msg: ChatMessage) {
  return msg.id ? jobs.speech.get(msg.id) : undefined
}

// 生成讲解语音；状态进注册表，切会话不丢
async function speak(msg: ChatMessage) {
  if (!msg.id || busy.value) return
  const state = speechOf(msg)
  if (state?.loading || state?.url) return
  jobs.speech.set(msg.id, { loading: true })
  try {
    const result = await requestSpeech(msg.id)
    jobs.speech.set(msg.id, { loading: false, url: result.url })
  } catch (e) {
    jobs.speech.set(msg.id, {
      loading: false,
      error: e instanceof Error ? e.message : '语音生成失败',
    })
  }
}

function animTaskOf(msg: ChatMessage): AnimTask | undefined {
  if (!msg.id) return undefined
  const taskId = jobs.animByMessage.get(msg.id)
  return taskId ? jobs.anims.get(taskId) : undefined
}

// 动画按钮文案：按任务状态给出当前动作与进度
function animLabel(msg: ChatMessage): string {
  const t = animTaskOf(msg)
  if (!t) return '动画演示'
  if (t.status === 'success') return '重新生成动画'
  if (t.status === 'failed') return '重试动画'
  return `渲染中（第 ${t.attempt} 次尝试）……`
}

// 轮询一个动画任务直到终态，状态持续写注册表；多处触发共用
async function pollTask(taskId: number) {
  for (;;) {
    await new Promise((r) => setTimeout(r, 2500))
    const task = await fetchTask(taskId)
    jobs.anims.set(taskId, task)
    if (task.status === 'success' || task.status === 'failed') return
  }
}

// 创建动画渲染任务并轮询进度直到终态；轮询写注册表，切会话不丢
async function animate(msg: ChatMessage) {
  if (!msg.id || busy.value) return
  const running = animTaskOf(msg)
  if (running && (running.status === 'pending' || running.status === 'rendering')) return
  try {
    const { task_id } = await requestAnimation(msg.id)
    jobs.animByMessage.set(msg.id, task_id)
    jobs.anims.set(task_id, await fetchTask(task_id))
    await pollTask(task_id)
  } catch (e) {
    msg.error = e instanceof Error ? e.message : '动画任务失败'
  }
}
</script>

<template>
  <main class="chat-shell">
    <aside class="sidebar">
      <div class="brand">
        <h1 class="brand-title">Gauss</h1>
        <p class="brand-sub">中学数学题解答助手</p>
      </div>
      <button type="button" class="new-btn" @click="newSession">＋ 新会话</button>
      <ul class="session-list">
        <li v-if="!sessions.length" class="session-empty">暂无会话</li>
        <li
          v-for="s in sessions"
          :key="s.id"
          :class="{ active: s.id === activeId }"
          @click="openSession(s.id)"
        >
          <span class="title">{{ s.title || '未命名会话' }}</span>
        </li>
      </ul>
    </aside>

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
            <div v-if="msg.id && msg.text" class="speech-row">
              <button
                v-if="!speechOf(msg)?.url"
                type="button"
                class="speech-btn"
                :disabled="speechOf(msg)?.loading || busy"
                @click="speak(msg)"
              >
                {{ speechOf(msg)?.loading ? '生成语音中……' : '语音讲解' }}
              </button>
              <audio v-if="speechOf(msg)?.url" :src="speechOf(msg)?.url" controls class="speech-audio" />
            </div>
            <div v-if="msg.id && msg.text" class="anim-row">
              <button
                type="button"
                class="speech-btn"
                :disabled="busy || animTaskOf(msg)?.status === 'rendering' || animTaskOf(msg)?.status === 'pending'"
                @click="animate(msg)"
              >
                {{ animLabel(msg) }}
              </button>
              <p v-if="animTaskOf(msg)?.status === 'failed'" class="anim-error">
                {{ animTaskOf(msg)?.error }}
              </p>
            </div>
            <video
              v-if="animTaskOf(msg)?.video_url"
              :src="animTaskOf(msg)?.video_url"
              controls
              class="anim-video"
            ></video>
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
  padding: 0.45rem 0.6rem;
  border-radius: 8px;
  cursor: pointer;
  font-size: 0.88rem;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.session-list li:hover {
  background: var(--color-background-mute);
}

.session-list li.active {
  background: #e3effd;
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
  display: flex;
  align-items: center;
  gap: 0.6rem;
  margin-top: 0.5rem;
  flex-wrap: wrap;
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
}

.anim-row {
  display: flex;
  align-items: center;
  gap: 0.6rem;
  margin-top: 0.35rem;
  flex-wrap: wrap;
}

.anim-error {
  color: #c0392b;
  font-size: 0.8rem;
  opacity: 0.85;
  margin: 0;
  word-break: break-all;
}

.anim-video {
  width: min(32rem, 100%);
  border-radius: 10px;
  border: 1px solid var(--color-border);
  margin-top: 0.5rem;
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
</style>
