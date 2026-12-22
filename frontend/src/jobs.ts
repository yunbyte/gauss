// 生成任务的全局注册表：语音、动画与解题流的进行时状态。
// 会话切换会按服务端数据重建消息列表，挂在消息对象上的临时状态
// 会随之丢失；这里按 ID 键控持有，渲染时查表，任务跨会话可见。
import { reactive } from 'vue'
import type { AnimTask } from '@/api'

export interface SolveJob {
  sessionId: string
  userText: string
  userImageUrl?: string
  text: string
  stageLabel?: string
  ocrMarkdown?: string
  tools: { label: string; summary: string }[]
  streaming: boolean
  error?: string
  model?: string
  reused?: boolean
  messageId?: number
}

export interface SpeechJob {
  loading: boolean
  url?: string
  error?: string
}

export const jobs = reactive({
  // 键：会话 ID（解题流一次一个会话一条）
  solves: new Map<string, SolveJob>(),
  // 键：消息 ID
  speech: new Map<number, SpeechJob>(),
  // 键：任务 ID；animByMessage 记录消息到任务的映射
  anims: new Map<number, AnimTask>(),
  animByMessage: new Map<number, number>(),
})
