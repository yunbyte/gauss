// 生成任务的全局注册表：语音、动画与解题流的进行时状态。
// 会话切换会按服务端数据重建消息列表，挂在消息对象上的临时状态
// 会随之丢失；这里按 ID 键控持有，渲染时查表，任务跨会话可见。
// 语音与动画是多版本模型：同一消息可积累多个版本，可单独删除。
import { reactive } from 'vue'
import type { AnimTask, SpeechVersion } from '@/api'

export type { SpeechVersion }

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
  kb_used?: boolean
  messageId?: number
}

export const jobs = reactive({
  // 键：会话 ID（解题流一次一个会话一条）
  solves: new Map<string, SolveJob>(),
  // 键：消息 ID → 语音版本列表（最新在前）
  speechVersions: new Map<number, SpeechVersion[]>(),
  speechBusy: new Map<number, boolean>(),
  speechErrors: new Map<number, string>(),
  // 键：任务 ID → 任务状态；任务列表按消息 ID 记录（最新在前）
  anims: new Map<number, AnimTask>(),
  animTasksByMessage: new Map<number, number[]>(),
})

// 轮询去重：同一任务只允许一个轮询循环在跑
export const pollingTasks = new Set<number>()
