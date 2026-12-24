<script setup lang="ts">
// 知识库核对界面：左侧原页图、右侧块列表，对照修改后确认入库。
// 块的增删改先落在本地，点「保存」整份提交给后端并取回重算的可疑标记；
// 「确认入库」把文档转入建索引 → 已入库，之后才参与解题检索。
import { computed, ref, watch } from 'vue'
import {
  confirmKbDocument,
  fetchKbReview,
  kbPageUrl,
  putKbChunks,
  resplitKbDocument,
  type KbChunk,
  type KbReview,
} from '@/api'

const props = defineProps<{ docId: string }>()
const emit = defineEmits<{ close: []; confirmed: [] }>()

const review = ref<KbReview | null>(null)
const chunks = ref<KbChunk[]>([])
const error = ref('')
const busy = ref(false)
const confirming = ref(false)
const dirty = ref(false)

const PAGE = computed(() => review.value?.file_type === 'pdf')
const page = ref(1)

// 光标位置按块记录，供「拆分」使用；未记录时拆在中点
const cursors = new Map<number, number>()

const KINDS = [
  { value: 'paper', label: '试卷' },
  { value: 'answer', label: '答案解析' },
  { value: 'notes', label: '讲义资料' },
]

const suspiciousLeft = computed(() => chunks.value.filter((c) => c.suspicious.length).length)

async function load(): Promise<void> {
  error.value = ''
  busy.value = true
  try {
    review.value = await fetchKbReview(props.docId)
    chunks.value = review.value.chunks.map((c) => ({ ...c }))
    dirty.value = false
    page.value = 1
  } catch (e) {
    error.value = e instanceof Error ? e.message : '获取核对数据失败'
  } finally {
    busy.value = false
  }
}

watch(() => props.docId, load, { immediate: true })

function markDirty(): void {
  dirty.value = true
}

async function save(): Promise<boolean> {
  error.value = ''
  busy.value = true
  try {
    const saved = await putKbChunks(props.docId, chunks.value)
    review.value = saved
    chunks.value = saved.chunks.map((c) => ({ ...c }))
    dirty.value = false
    return true
  } catch (e) {
    error.value = e instanceof Error ? e.message : '保存修改失败'
    return false
  } finally {
    busy.value = false
  }
}

async function confirmDoc(): Promise<void> {
  if (dirty.value && !(await save())) return
  confirming.value = true
  error.value = ''
  try {
    const doc = await confirmKbDocument(props.docId)
    if (doc.status === 'failed') {
      error.value = doc.error || '确认入库失败'
      return
    }
    emit('confirmed')
    emit('close')
  } catch (e) {
    error.value = e instanceof Error ? e.message : '确认入库失败'
  } finally {
    confirming.value = false
  }
}

async function changeKind(kind: string, event?: Event): Promise<void> {
  if (!review.value || kind === review.value.doc_kind) return
  if (dirty.value && !window.confirm('重新切分会丢弃尚未保存的修改，确定继续？')) {
    // 取消时把下拉框拨回原类型
    if (event) (event.target as HTMLSelectElement).value = review.value.doc_kind
    return
  }
  error.value = ''
  busy.value = true
  try {
    const resplit = await resplitKbDocument(props.docId, kind)
    review.value = resplit
    chunks.value = resplit.chunks.map((c) => ({ ...c }))
    dirty.value = false
  } catch (e) {
    error.value = e instanceof Error ? e.message : '重新切分失败'
  } finally {
    busy.value = false
  }
}

function selectChunk(chunk: KbChunk): void {
  if (PAGE.value && chunk.page_from) page.value = chunk.page_from
}

function goPage(delta: number): void {
  const total = review.value?.pages || 1
  page.value = Math.min(total, Math.max(1, page.value + delta))
}

function removeChunk(index: number): void {
  chunks.value.splice(index, 1)
  markDirty()
}

function addChunk(index: number): void {
  const prev = chunks.value[index]
  chunks.value.splice(index + 1, 0, {
    seq: 0,
    kind: prev?.kind ?? review.value?.doc_kind ?? 'notes',
    q_from: null,
    q_to: null,
    title: '',
    page_from: prev?.page_from ?? null,
    page_to: prev?.page_to ?? null,
    text: '',
    suspicious: [],
  })
  markDirty()
}

function mergeUp(index: number): void {
  const prev = chunks.value[index - 1]
  const cur = chunks.value[index]
  if (!prev || !cur) return
  prev.text = `${prev.text}\n${cur.text}`.trim()
  if (prev.q_from === null || (cur.q_from !== null && cur.q_from < prev.q_from)) prev.q_from = cur.q_from
  if (cur.q_to !== null && (prev.q_to === null || cur.q_to > prev.q_to)) prev.q_to = cur.q_to
  if (!prev.title && cur.title) prev.title = cur.title
  if (prev.page_from === null || (cur.page_from !== null && cur.page_from < prev.page_from)) prev.page_from = cur.page_from
  if (cur.page_to !== null && (prev.page_to === null || cur.page_to > prev.page_to)) prev.page_to = cur.page_to
  chunks.value.splice(index, 1)
  markDirty()
}

function rememberCursor(chunk: KbChunk, event: Event): void {
  const el = event.target as HTMLTextAreaElement
  cursors.set(chunk.seq, el.selectionStart)
}

function splitChunk(index: number): void {
  const chunk = chunks.value[index]
  if (!chunk) return
  const at = cursors.get(chunk.seq) ?? Math.floor(chunk.text.length / 2)
  const head = chunk.text.slice(0, at).trim()
  const tail = chunk.text.slice(at).trim()
  if (!head || !tail) return
  chunk.text = head
  chunks.value.splice(index + 1, 0, {
    seq: 0,
    kind: chunk.kind,
    q_from: null,
    q_to: null,
    title: chunk.title,
    page_from: chunk.page_from,
    page_to: chunk.page_to,
    text: tail,
    suspicious: [],
  })
  markDirty()
}

function numberLabel(chunk: KbChunk): string {
  if (chunk.q_from === null) return '—'
  return chunk.q_to && chunk.q_to !== chunk.q_from ? `${chunk.q_from}~${chunk.q_to}` : `${chunk.q_from}`
}
</script>

<template>
  <div class="kb-review-overlay">
    <div class="kb-review">
      <header class="kb-review-head">
        <span class="kb-review-name" :title="review?.filename">{{ review?.filename }}</span>
        <select
          class="kb-review-kind"
          :value="review?.doc_kind"
          :disabled="busy"
          @change="changeKind(($event.target as HTMLSelectElement).value, $event)"
        >
          <option v-for="k in KINDS" :key="k.value" :value="k.value">{{ k.label }}</option>
        </select>
        <span class="kb-review-suspect" :class="{ clean: suspiciousLeft === 0 }">
          可疑 {{ suspiciousLeft }} 块
        </span>
        <span class="kb-review-grow"></span>
        <button type="button" class="kb-btn" :disabled="busy" @click="save">
          {{ busy ? '处理中……' : '保存' }}
        </button>
        <button type="button" class="kb-btn primary" :disabled="busy || confirming" @click="confirmDoc">
          {{ confirming ? '建索引中……' : '确认入库' }}
        </button>
        <button type="button" class="kb-btn" :disabled="busy" @click="emit('close')">返回</button>
      </header>
      <p v-if="error" class="kb-review-error">{{ error }}</p>
      <div class="kb-review-body">
        <div v-if="PAGE" class="kb-review-page">
          <div class="kb-page-toolbar">
            <button type="button" class="kb-btn" :disabled="page <= 1" @click="goPage(-1)">上一页</button>
            <span>第 {{ page }} / {{ review?.pages || 1 }} 页</span>
            <button type="button" class="kb-btn" :disabled="page >= (review?.pages || 1)" @click="goPage(1)">下一页</button>
          </div>
          <img class="kb-page-img" :src="kbPageUrl(props.docId, page)" alt="原页" />
        </div>
        <div class="kb-review-chunks">
          <template v-for="(chunk, index) in chunks" :key="index">
            <div v-if="index > 0" class="kb-insert" title="在此处补一块">
              <button type="button" @click="addChunk(index - 1)">＋</button>
            </div>
            <section
              class="kb-chunk"
              :class="{ suspect: chunk.suspicious.length }"
              @click="selectChunk(chunk)"
            >
              <div class="kb-chunk-head">
                <span class="kb-chunk-no">{{ numberLabel(chunk) }}</span>
                <span v-if="chunk.page_from" class="kb-chunk-page">第 {{ chunk.page_from }}{{ chunk.page_to && chunk.page_to !== chunk.page_from ? `~${chunk.page_to}` : '' }} 页</span>
                <span v-if="chunk.kind === 'question' || chunk.kind === 'answer'" class="kb-chunk-range">
                  题号
                  <input v-model.number="chunk.q_from" type="number" min="1" max="40" @input="markDirty" />
                  ~
                  <input v-model.number="chunk.q_to" type="number" min="1" max="40" @input="markDirty" />
                </span>
                <input
                  v-else
                  v-model="chunk.title"
                  class="kb-chunk-title"
                  placeholder="标题"
                  @input="markDirty"
                />
                <span class="kb-chunk-grow"></span>
                <button type="button" class="kb-mini" :disabled="index === 0" title="并入上一块" @click.stop="mergeUp(index)">上合并</button>
                <button type="button" class="kb-mini" title="按光标处拆分" @click.stop="splitChunk(index)">拆分</button>
                <button type="button" class="kb-mini danger" @click.stop="removeChunk(index)">删除</button>
              </div>
              <ul v-if="chunk.suspicious.length" class="kb-chunk-marks">
                <li v-for="mark in chunk.suspicious" :key="mark">{{ mark }}</li>
              </ul>
              <textarea
                v-model="chunk.text"
                rows="4"
                spellcheck="false"
                @input="markDirty"
                @click="rememberCursor(chunk, $event)"
                @keyup="rememberCursor(chunk, $event)"
              ></textarea>
            </section>
          </template>
          <p v-if="!chunks.length" class="kb-review-empty">
            {{ busy ? '加载中……' : '没有内容块。' }}
          </p>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.kb-review-overlay {
  position: fixed;
  inset: 0;
  background: rgba(15, 18, 25, 0.55);
  display: flex;
  align-items: stretch;
  justify-content: center;
  z-index: 60;
}
.kb-review {
  background: var(--panel-bg, #fff);
  color: inherit;
  width: min(1400px, 96vw);
  margin: 1.4rem auto;
  border-radius: 12px;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}
.kb-review-head {
  display: flex;
  align-items: center;
  gap: 0.8rem;
  padding: 0.8rem 1.2rem;
  border-bottom: 1px solid rgba(128, 128, 128, 0.25);
}
.kb-review-name {
  font-weight: 600;
  max-width: 22rem;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.kb-review-grow {
  flex: 1 1 0;
}
.kb-review-suspect {
  font-size: 0.9rem;
  color: #c0392b;
}
.kb-review-suspect.clean {
  color: #27864a;
}
.kb-review-error {
  margin: 0;
  padding: 0.5rem 1.2rem;
  color: #c0392b;
  font-size: 0.9rem;
}
.kb-btn {
  border: 1px solid rgba(128, 128, 128, 0.4);
  background: transparent;
  color: inherit;
  border-radius: 8px;
  padding: 0.35rem 0.9rem;
  cursor: pointer;
  font-size: 0.9rem;
}
.kb-btn.primary {
  background: #4a6cf7;
  border-color: #4a6cf7;
  color: #fff;
}
.kb-btn:disabled {
  opacity: 0.5;
  cursor: default;
}
.kb-review-body {
  flex: 1 1 0;
  display: flex;
  min-height: 0;
}
.kb-review-page {
  flex: 0 0 58%;
  display: flex;
  flex-direction: column;
  border-right: 1px solid rgba(128, 128, 128, 0.25);
  min-width: 0;
}
.kb-review-page.full {
  flex: 1 1 0;
}
.kb-page-toolbar {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 1rem;
  padding: 0.5rem;
  font-size: 0.9rem;
}
.kb-page-img {
  flex: 1 1 0;
  width: 100%;
  object-fit: contain;
  min-height: 0;
  background: rgba(128, 128, 128, 0.08);
}
.kb-review-chunks {
  flex: 1 1 0;
  overflow-y: auto;
  padding: 0.8rem 1rem;
  display: flex;
  flex-direction: column;
  gap: 0.4rem;
}
.kb-insert {
  text-align: center;
}
.kb-insert button {
  border: 1px dashed rgba(128, 128, 128, 0.5);
  background: transparent;
  color: inherit;
  border-radius: 50%;
  width: 1.6rem;
  height: 1.6rem;
  cursor: pointer;
}
.kb-chunk {
  border: 1px solid rgba(128, 128, 128, 0.3);
  border-radius: 10px;
  padding: 0.5rem 0.7rem;
}
.kb-chunk.suspect {
  border-color: #e2a03f;
  background: rgba(226, 160, 63, 0.08);
}
.kb-chunk-head {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  margin-bottom: 0.35rem;
  flex-wrap: wrap;
}
.kb-chunk-no {
  font-weight: 700;
  min-width: 2.2rem;
}
.kb-chunk-page {
  font-size: 0.8rem;
  opacity: 0.7;
}
.kb-chunk-range,
.kb-chunk-title {
  font-size: 0.85rem;
}
.kb-chunk-range input {
  width: 3.4rem;
}
.kb-chunk-title {
  width: 10rem;
}
.kb-chunk-grow {
  flex: 1 1 0;
}
.kb-mini {
  border: 1px solid rgba(128, 128, 128, 0.4);
  background: transparent;
  color: inherit;
  border-radius: 6px;
  font-size: 0.78rem;
  padding: 0.15rem 0.45rem;
  cursor: pointer;
}
.kb-mini.danger {
  color: #c0392b;
}
.kb-mini:disabled {
  opacity: 0.4;
  cursor: default;
}
.kb-chunk-marks {
  margin: 0 0 0.35rem;
  padding: 0 0 0 1.1rem;
  color: #c0392b;
  font-size: 0.8rem;
}
.kb-chunk textarea {
  width: 100%;
  box-sizing: border-box;
  resize: vertical;
  font: inherit;
  line-height: 1.5;
  border: 1px solid rgba(128, 128, 128, 0.3);
  border-radius: 8px;
  background: transparent;
  color: inherit;
  padding: 0.4rem 0.5rem;
}
.kb-review-empty {
  text-align: center;
  opacity: 0.6;
}
</style>
