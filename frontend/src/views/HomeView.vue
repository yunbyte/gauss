<script setup lang="ts">
// 聊天主页面：消息流、阶段状态与模型切换。M2 为单轮问答，多轮追问与历史恢复在 M3 实现。
import { nextTick, onMounted, reactive, ref } from 'vue'
import ChatInput from '@/components/ChatInput.vue'
import MdRender from '@/components/MdRender.vue'
import { fetchModels, solveStream, type ModelInfo } from '@/api'
import type { ChatSendPayload } from '@/types'

interface ChatMessage {
  role: 'user' | 'assistant'
  text: string
  imageUrl?: string
  stageLabel?: string
  ocrMarkdown?: string
  streaming?: boolean
  error?: string
  model?: string
}

const messages = ref<ChatMessage[]>([])
const busy = ref(false)
const models = ref<ModelInfo[]>([])
const currentModel = ref('')
const listEl = ref<HTMLElement | null>(null)

onMounted(async () => {
  try {
    const result = await fetchModels()
    models.value = result.models
    // 默认模型缺密钥时落到第一个可用模型，避免一上来就发出必失败的请求
    const def = result.models.find((m) => m.alias === result.default)
    currentModel.value = def?.available
      ? result.default
      : (result.models.find((m) => m.available)?.alias ?? result.default)
  } catch {
    // 清单拿不到时仍可对话：空模型名走后端默认模型
  }
})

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
    await solveStream(
      { text: payload.text, image: payload.image, model: currentModel.value },
      (ev) => {
        if (ev.event === 'stage') {
          if (ev.data.stage === 'ocr' && ev.data.status === 'done') {
            assistant.ocrMarkdown = ev.data.markdown
          }
          if (ev.data.status === 'running') assistant.stageLabel = ev.data.label
        } else if (ev.event === 'delta') {
          assistant.text += ev.data.text
          void scrollToBottom()
        } else if (ev.event === 'done') {
          assistant.model = ev.data.model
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
  }
}
</script>

<template>
  <main class="chat-home">
    <header class="page-head">
      <h1>gauss · 数学题解答助手</h1>
      <select v-model="currentModel" class="model-select" title="解题模型">
        <option v-for="m in models" :key="m.alias" :value="m.alias" :disabled="!m.available">
          {{ m.alias }}{{ m.available ? '' : '（缺密钥）' }}
        </option>
      </select>
    </header>

    <section ref="listEl" class="messages">
      <div v-if="!messages.length" class="empty">
        <p>上传题目图片、粘贴屏幕截图，或直接输入文字。</p>
        <p>解答包含思路、步骤与答案，公式自动排版。</p>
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
          <p v-if="msg.error" class="error">{{ msg.error }}</p>
          <MdRender v-if="msg.text" :source="msg.streaming ? msg.text + ' ▍' : msg.text" />
          <p v-if="msg.model" class="model-tag">{{ msg.model }}</p>
        </div>
      </div>
    </section>

    <ChatInput :busy="busy" @send="onSend" />
  </main>
</template>

<style scoped>
.chat-home {
  flex: 1;
  display: flex;
  flex-direction: column;
  min-height: 0;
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

.model-select {
  border: 1px solid var(--color-border);
  border-radius: 8px;
  background: var(--color-background-soft);
  color: var(--color-text);
  padding: 0.3rem 0.5rem;
  font-size: 0.9rem;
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

.model-tag {
  margin-top: 0.4rem;
  font-size: 0.75rem;
  opacity: 0.55;
  text-align: right;
}
</style>
