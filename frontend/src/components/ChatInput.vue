<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue'
import { prepareImage } from '@/utils/image'
import type { ChatSendPayload } from '@/types'
import type { ModelInfo } from '@/api'

// 聊天输入框：文字 + 题目图片（上传/粘贴/屏幕截图）。
// 左下角为图片与截图按钮，右下角为模型选择与发送。

const props = defineProps<{
  busy: boolean
  models: ModelInfo[]
  modelsHint: string
}>()

const model = defineModel<string>('model', { default: '' })

const emit = defineEmits<{ send: [payload: ChatSendPayload] }>()

const text = ref('')
const imageBlob = ref<Blob | null>(null)
const previewUrl = ref('')
const previewName = ref('')
const error = ref('')
const screenshotLoading = ref(false)
const fileInput = ref<HTMLInputElement | null>(null)
const dragOver = ref(false)

async function attach(file: File | Blob) {
  error.value = ''
  try {
    const prepared = await prepareImage(file)
    if (previewUrl.value) URL.revokeObjectURL(previewUrl.value)
    imageBlob.value = prepared.blob
    previewUrl.value = prepared.url
    previewName.value = file instanceof File ? file.name : '屏幕截图'
  } catch {
    error.value = '图片读取失败，请换一张试试'
  }
}

function removeImage() {
  if (previewUrl.value) URL.revokeObjectURL(previewUrl.value)
  imageBlob.value = null
  previewUrl.value = ''
  previewName.value = ''
}

function onPick(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  if (file) attach(file)
  input.value = ''
}

// 屏幕截图：getDisplayMedia 抓一帧当前画面当题目图片。
// 该 API 仅在安全上下文（本机/HTTPS）可用，局域网 IP 访问时给出提示。
async function captureScreen() {
  error.value = ''
  if (!navigator.mediaDevices?.getDisplayMedia) {
    error.value = '当前访问方式不支持网页截图（需本机或 HTTPS 访问）；可用系统截图后直接粘贴'
    return
  }
  screenshotLoading.value = true
  let stream: MediaStream | null = null
  try {
    stream = await navigator.mediaDevices.getDisplayMedia({ video: true })
    const video = document.createElement('video')
    video.srcObject = stream
    await video.play()
    // 等一帧元数据就绪再截，避免拿到 0×0 黑帧
    await new Promise((resolve) => setTimeout(resolve, 300))
    const canvas = document.createElement('canvas')
    canvas.width = video.videoWidth
    canvas.height = video.videoHeight
    canvas.getContext('2d')!.drawImage(video, 0, 0)
    stream.getTracks().forEach((t) => t.stop())
    const blob = await new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, 'image/png'))
    if (!blob) throw new Error('no frame')
    await attach(blob)
  } catch {
    error.value = error.value || '截图已取消或失败'
  } finally {
    stream?.getTracks().forEach((t) => t.stop())
    screenshotLoading.value = false
  }
}

function onDrop(event: DragEvent) {
  dragOver.value = false
  const file = event.dataTransfer?.files?.[0]
  if (file && file.type.startsWith('image/')) attach(file)
}

function onPaste(event: ClipboardEvent) {
  const item = Array.from(event.clipboardData?.items ?? []).find((i) => i.type.startsWith('image/'))
  const file = item?.getAsFile()
  if (file) attach(file)
}

function onEnter(event: KeyboardEvent) {
  // 中文输入法组词确认的 Enter 不发送
  if (!event.isComposing) {
    event.preventDefault()
    submit()
  }
}

function submit() {
  const value = text.value.trim()
  if (props.busy || (!value && !imageBlob.value)) return
  // 预览 URL 的归属权移交给父组件（用户消息气泡），这里不再撤销
  emit('send', { text: value, image: imageBlob.value, imageUrl: previewUrl.value })
  text.value = ''
  imageBlob.value = null
  previewUrl.value = ''
  previewName.value = ''
}

onMounted(() => document.addEventListener('paste', onPaste))
onUnmounted(() => document.removeEventListener('paste', onPaste))
</script>

<template>
  <section
    class="chat-input"
    :class="{ over: dragOver }"
    @dragover.prevent="dragOver = true"
    @dragleave="dragOver = false"
    @drop.prevent="onDrop"
  >
    <div v-if="previewUrl" class="attach">
      <img :src="previewUrl" alt="题目图片预览" />
      <div class="attach-info">
        <span class="attach-name">{{ previewName }}</span>
        <button type="button" @click="removeImage">移除</button>
      </div>
    </div>
    <textarea
      v-model="text"
      rows="2"
      placeholder="输入题目文字，或粘贴/上传/截图题目图片；Enter 发送，Shift+Enter 换行"
      :disabled="busy"
      @keydown.enter.exact="onEnter"
    ></textarea>
    <p v-if="error" class="error">{{ error }}</p>
    <div class="toolbar">
      <div class="toolbar-left">
        <button
          type="button"
          class="tool-btn"
          :disabled="busy"
          title="上传题目图片"
          @click="fileInput?.click()"
        >
          图片
        </button>
        <button
          type="button"
          class="tool-btn"
          :disabled="busy || screenshotLoading"
          title="截取屏幕画面作为题目图片"
          @click="captureScreen"
        >
          {{ screenshotLoading ? '截图…' : '截图' }}
        </button>
        <input ref="fileInput" type="file" accept="image/*" hidden @change="onPick" />
      </div>
      <div class="toolbar-right">
        <span v-if="modelsHint" class="models-hint">{{ modelsHint }}</span>
        <select v-model="model" class="model-select" title="解题模型">
          <option v-for="m in models" :key="m.alias" :value="m.alias" :disabled="!m.available">
            {{ m.alias }}{{ m.available ? '' : '（缺密钥）' }}
          </option>
        </select>
        <button
          type="button"
          class="send-btn"
          :disabled="busy || (!text.trim() && !imageBlob)"
          @click="submit"
        >
          发送
        </button>
      </div>
    </div>
  </section>
</template>

<style scoped>
.chat-input {
  border: 1px solid var(--color-border);
  border-radius: 12px;
  background: var(--color-background-soft);
  padding: 0.55rem 0.7rem;
  transition: border-color 0.2s;
}

.chat-input:focus-within {
  border-color: #3b82f6;
}

.chat-input.over {
  border: 2px dashed #3b82f6;
  padding: 0.45rem 0.6rem;
}

.attach {
  display: flex;
  align-items: center;
  gap: 0.7rem;
  margin-bottom: 0.55rem;
}

.attach img {
  height: 5.5rem;
  border-radius: 8px;
  border: 1px solid var(--color-border);
}

.attach-info {
  display: flex;
  flex-direction: column;
  gap: 0.35rem;
  font-size: 0.85rem;
}

.attach-name {
  opacity: 0.7;
}

.attach-info button {
  align-self: flex-start;
  border: 1px solid var(--color-border);
  background: var(--color-background);
  color: var(--color-text);
  border-radius: 8px;
  padding: 0.2rem 0.7rem;
  cursor: pointer;
}

textarea {
  width: 100%;
  resize: none;
  border: none;
  outline: none;
  padding: 0.35rem 0.15rem;
  font: inherit;
  color: var(--color-text);
  background: transparent;
}

.error {
  color: #c0392b;
  margin: 0.25rem 0 0;
  font-size: 0.82rem;
}

.toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.6rem;
  margin-top: 0.35rem;
}

.toolbar-left,
.toolbar-right {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  min-width: 0;
}

/* 图片与截图两个按钮之间的间距比其它邻居更大 */
.toolbar-left {
  gap: 1rem;
}

.tool-btn {
  border: 1px solid var(--color-border);
  background: #e7edf6;
  color: var(--color-text);
  border-radius: 8px;
  /* 与发送按钮同尺寸（同宽同高）；两字标签经字距与缩进均匀分布 */
  width: 3.9rem;
  padding: 0.32rem 0;
  text-align: center;
  cursor: pointer;
  font-size: 0.88rem;
  letter-spacing: 0.35em;
  text-indent: 0.35em;
}

.tool-btn:hover:not(:disabled) {
  border-color: #3b82f6;
}

.tool-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.models-hint {
  font-size: 0.78rem;
  color: #c0392b;
  opacity: 0.85;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.model-select {
  border: 1px solid var(--color-border);
  border-radius: 8px;
  background: var(--color-background);
  color: var(--color-text);
  padding: 0.28rem 0.45rem;
  font-size: 0.88rem;
  max-width: 14rem;
}

.send-btn {
  background: #2563eb;
  color: #fff;
  /* 透明边框与图片/截图按钮对齐，保证三者同宽同高 */
  border: 1px solid transparent;
  border-radius: 8px;
  width: 3.9rem;
  padding: 0.32rem 0;
  text-align: center;
  cursor: pointer;
  font-size: 0.88rem;
}

.send-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

@media (max-width: 640px) {
  .toolbar {
    flex-direction: column;
    align-items: stretch;
  }

  .toolbar-right {
    justify-content: flex-end;
  }
}
</style>
