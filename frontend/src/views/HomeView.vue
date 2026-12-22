<script setup lang="ts">
// 聊天主页面：会话侧栏、消息流、工具调用轨迹与模型切换。
// 多轮追问基于服务端会话历史；刷新后经 localStorage 恢复当前会话。
import { computed, nextTick, onMounted, reactive, ref } from 'vue'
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
import type { ChatSendPayload } from '@/types'

interface ToolTrace {
  label: string
  summary: string
}

interface ChatMessage {
  role: 'user' | 'assistant'
  text: string
  id?: number
  imageUrl?: string
  stageLabel?: string
  ocrMarkdown?: string
  tools?: ToolTrace[]
  streaming?: boolean
  error?: string
  model?: string
  speechUrl?: string
  speechLoading?: boolean
  animTask?: AnimTask
  animPolling?: boolean
}

const ACTIVE_KEY = 'gauss.activeSession'

const messages = ref<ChatMessage[]>([])
const busy = ref(false)
const models = ref<ModelInfo[]>([])
const currentModel = ref('')
const sessions = ref<SessionInfo[]>([])
const activeId = ref('')
const listEl = ref<HTMLElement | null>(null)
const modelsError = ref(false)

const noModelAvailable = computed(
  () => models.value.length > 0 && !models.value.some((m) => m.available),
)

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
  await scrollToBottom(true)
}

// 生成讲解语音并就地播放；生成过的消息直接复用服务端缓存的音频
async function speak(msg: ChatMessage) {
  if (!msg.id || msg.speechLoading || msg.speechUrl) return
  msg.speechLoading = true
  try {
    const result = await requestSpeech(msg.id)
    msg.speechUrl = result.url
  } catch (e) {
    msg.error = e instanceof Error ? e.message : '语音生成失败'
  } finally {
    msg.speechLoading = false
  }
}

// 创建动画渲染任务并轮询进度直到终态；失败后可再次点击重试
async function animate(msg: ChatMessage) {
  if (!msg.id || msg.animPolling) return
  msg.animPolling = true
  try {
    const { task_id } = await requestAnimation(msg.id)
    msg.animTask = await fetchTask(task_id)
    for (;;) {
      await new Promise((r) => setTimeout(r, 2500))
      msg.animTask = await fetchTask(task_id)
      if (msg.animTask.status === 'success' || msg.animTask.status === 'failed') break
    }
  } catch (e) {
    msg.error = e instanceof Error ? e.message : '动画任务失败'
  } finally {
    msg.animPolling = false
  }
}

// 动画按钮文案：按任务状态给出当前动作与进度
function animLabel(msg: ChatMessage): string {
  const t = msg.animTask
  if (!t || msg.animPolling) {
    return t && t.status === 'rendering' ? `渲染中（第 ${t.attempt} 次尝试）……` : '生成动画'
  }
  if (t.status === 'success') return '重新生成动画'
  if (t.status === 'failed') return '重试动画'
  return `生成中（第 ${t.attempt} 次尝试）……`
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
  const assistant = reactive<ChatMessage>({ role: 'assistant', text: '', streaming: true })
  messages.value.push({
    role: 'user',
    text: payload.text,
    imageUrl: payload.imageUrl || undefined,
  })
  messages.value.push(assistant)
  busy.value = true
  await scrollToBottom(true)
  try {
    // 首条消息时才真正创建会话，空会话不落库
    if (!activeId.value) activeId.value = (await createSession()).id
    localStorage.setItem(ACTIVE_KEY, activeId.value)
    await solveStream(
      { sessionId: activeId.value, text: payload.text, image: payload.image, model: currentModel.value },
      (ev) => {
        if (ev.event === 'stage') {
          if (ev.data.stage === 'ocr' && ev.data.status === 'done') {
            assistant.ocrMarkdown = ev.data.markdown
          }
          if (ev.data.status === 'running') assistant.stageLabel = ev.data.label
        } else if (ev.event === 'delta') {
          assistant.text += ev.data.text
          void scrollToBottom()
        } else if (ev.event === 'tool') {
          assistant.tools = [...(assistant.tools ?? []), { label: ev.data.label, summary: ev.data.summary }]
        } else if (ev.event === 'done') {
          assistant.model = ev.data.model
          assistant.id = ev.data.message_id ?? undefined
        } else if (ev.event === 'error') {
          assistant.error = ev.data.message
        }
      },
    )
  } catch (e) {
    assistant.error = e instanceof Error ? e.message : '请求失败'
  } finally {
    assistant.streaming = false
    assistant.stageLabel = undefined
    busy.value = false
    void scrollToBottom()
    void refreshSessions()
  }
}
</script>

<template>
  <main class="chat-shell">
    <aside class="sidebar">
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
      <header class="page-head">
        <h1>gauss · 数学题解答助手</h1>
        <div class="head-right">
          <span v-if="modelsError" class="head-hint">模型清单获取失败，将使用后端默认模型</span>
          <span v-else-if="noModelAvailable" class="head-hint">所有模型均缺密钥，请在 secrets.json 配置</span>
          <select v-model="currentModel" class="model-select" title="解题模型">
            <option v-for="m in models" :key="m.alias" :value="m.alias" :disabled="!m.available">
              {{ m.alias }}{{ m.available ? '' : '（缺密钥）' }}
            </option>
          </select>
        </div>
      </header>

      <section ref="listEl" class="messages">
        <div v-if="!messages.length" class="empty">
          <p>上传题目图片、粘贴屏幕截图，或直接输入文字。</p>
          <p>解答包含思路、步骤与答案，公式自动排版，支持继续追问。</p>
        </div>

        <div v-for="(msg, i) in messages" :key="i" class="msg" :class="msg.role">
          <img v-if="msg.imageUrl" :src="msg.imageUrl" class="msg-image" alt="题目图片" />
          <div v-if="msg.role === 'user' && msg.text" class="bubble user-bubble">{{ msg.text }}</div>
          <div v-else-if="msg.role === 'assistant'" class="bubble assistant-bubble">
            <p v-if="msg.stageLabel" class="stage">{{ msg.stageLabel }}……</p>
            <details v-if="msg.ocrMarkdown" class="ocr">
              <summary>题目识别文本</summary>
              <div class="ocr-body">
                <MdRender :source="msg.ocrMarkdown" />
              </div>
            </details>
            <ul v-if="msg.tools?.length" class="tools">
              <li v-for="(t, j) in msg.tools" :key="j">{{ t.label }} · {{ t.summary }}</li>
            </ul>
            <p v-if="msg.error" class="error">{{ msg.error }}</p>
            <MdRender v-if="msg.text" :source="msg.streaming ? msg.text + ' ▍' : msg.text" />
            <div v-if="msg.id && msg.text && !msg.streaming" class="speech-row">
              <button
                v-if="!msg.speechUrl"
                type="button"
                class="speech-btn"
                :disabled="msg.speechLoading"
                @click="speak(msg)"
              >
                {{ msg.speechLoading ? '生成语音中……' : '朗读讲解' }}
              </button>
              <audio v-if="msg.speechUrl" :src="msg.speechUrl" controls class="speech-audio" />
            </div>
            <div v-if="msg.id && msg.text && !msg.streaming" class="anim-row">
              <button
                type="button"
                class="speech-btn"
                :disabled="msg.animPolling || (msg.animTask?.status === 'rendering')"
                @click="animate(msg)"
              >
                {{ animLabel(msg) }}
              </button>
              <p v-if="msg.animTask?.status === 'failed'" class="anim-error">
                {{ msg.animTask.error }}
              </p>
            </div>
            <video
              v-if="msg.animTask?.video_url"
              :src="msg.animTask.video_url"
              controls
              class="anim-video"
            ></video>
            <p v-if="msg.model" class="model-tag">{{ msg.model }}</p>
          </div>
        </div>
      </section>

      <ChatInput :busy="busy" @send="onSend" />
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
  width: 14rem;
  flex-shrink: 0;
  display: flex;
  flex-direction: column;
  border-right: 1px solid var(--color-border);
  padding: 0.9rem 0.6rem 0.6rem;
  margin-right: 1.2rem;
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

.chat {
  flex: 1;
  display: flex;
  flex-direction: column;
  min-height: 0;
  min-width: 0;
  padding-bottom: 1rem;
}

.page-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 1rem;
  padding: 0.9rem 0;
  border-bottom: 1px solid var(--color-border);
}

.page-head h1 {
  margin: 0;
  font-size: 1.25rem;
  color: var(--color-heading);
}

.head-right {
  display: flex;
  align-items: center;
  gap: 0.6rem;
}

.head-hint {
  font-size: 0.8rem;
  color: #c0392b;
  opacity: 0.85;
}

.model-select {
  border: 1px solid var(--color-border);
  border-radius: 8px;
  background: var(--color-background-soft);
  color: var(--color-text);
  padding: 0.3rem 0.5rem;
  font-size: 0.9rem;
}

.session-empty {
  padding: 0.45rem 0.6rem;
  font-size: 0.85rem;
  opacity: 0.5;
  text-align: center;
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
  max-width: min(52rem, 100%);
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
  font-size: 1.02rem;
  margin: 0.7rem 0 0.35rem;
  padding-bottom: 0.2rem;
  border-bottom: 1px dashed var(--color-border);
}

.error {
  color: #c0392b;
  margin: 0.2rem 0;
  font-size: 0.9rem;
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
  background: var(--color-background-soft);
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

.model-tag {
  margin-top: 0.4rem;
  font-size: 0.75rem;
  opacity: 0.55;
  text-align: right;
}

@media (max-width: 760px) {
  .sidebar {
    display: none;
  }
}
</style>
