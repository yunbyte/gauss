<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue'
import { prepareImage } from '@/utils/image'
import type { ChatSendPayload } from '@/types'

// 聊天输入区：文字 + 单张题目图片（选择/拖拽/粘贴），Enter 发送、Shift+Enter 换行。

const props = defineProps<{ busy: boolean }>()
const emit = defineEmits<{ send: [payload: ChatSendPayload] }>()

const text = ref('')
const imageBlob = ref<Blob | null>(null)
const previewUrl = ref('')
const previewName = ref('')
const error = ref('')
const fileInput = ref<HTMLInputElement | null>(null)
const dragOver = ref(false)

async function attach(file: File | Blob) {
  error.value = ''
  try {
    const prepared = await prepareImage(file)
    if (previewUrl.value) URL.revokeObjectURL(previewUrl.value)
    imageBlob.value = prepared.blob
    previewUrl.value = prepared.url
    previewName.value = file instanceof File ? file.name : '粘贴的截图'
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
    <p v-if="error" class="error">{{ error }}</p>
    <div class="row">
      <button
        type="button"
        class="attach-btn"
        :disabled="busy"
        title="上传题目图片"
        @click="fileInput?.click()"
      >
        图片
      </button>
      <textarea
        v-model="text"
        rows="2"
        placeholder="输入题目文字，或粘贴截图/上传图片；Enter 发送，Shift+Enter 换行"
        :disabled="busy"
        @keydown.enter.exact="onEnter"
      ></textarea>
      <button
        type="button"
        class="send-btn"
        :disabled="busy || (!text.trim() && !imageBlob)"
        @click="submit"
      >
        发送
      </button>
    </div>
    <input ref="fileInput" type="file" accept="image/*" hidden @change="onPick" />
  </section>
</template>

<style scoped>
.chat-input {
  border-top: 1px solid var(--color-border);
  padding-top: 0.8rem;
}

.chat-input.over {
  outline: 2px dashed #3b82f6;
  outline-offset: -6px;
  border-radius: 10px;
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

.attach-info button,
.attach-btn {
  border: 1px solid var(--color-border);
  background: var(--color-background-soft);
  color: var(--color-text);
  border-radius: 8px;
  padding: 0.25rem 0.7rem;
  cursor: pointer;
}

.attach-info button:disabled,
.attach-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.row {
  display: flex;
  gap: 0.6rem;
  align-items: flex-end;
}

.attach-btn {
  padding: 0.55rem 0.8rem;
}

.row textarea {
  flex: 1;
  resize: none;
  border: 1px solid var(--color-border);
  border-radius: 10px;
  padding: 0.55rem 0.7rem;
  font: inherit;
  color: var(--color-text);
  background: var(--color-background-soft);
}

.row textarea:focus {
  outline: 1.5px solid #3b82f6;
}

.send-btn {
  background: #2563eb;
  color: #fff;
  border: none;
  border-radius: 10px;
  padding: 0.55rem 1.1rem;
  cursor: pointer;
}

.send-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.error {
  color: #c0392b;
  margin: 0.3rem 0;
  font-size: 0.85rem;
}
</style>
