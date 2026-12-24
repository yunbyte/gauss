// 生成任务的全局注册表：讲题视频与解题流的进行时状态。
// 会话切换会按服务端数据重建消息列表，挂在消息对象上的临时状态
// 会随之丢失；这里按 ID 键控持有，渲染时查表，任务跨会话可见。
// 讲题视频每条消息至多一版，生成幂等（已有成功成片直接返回）。
import { reactive } from 'vue'
import type { KbRef, VideoTask } from '@/api'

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
  kb_refs?: KbRef[]
  messageId?: number
}

export const jobs = reactive({
  // 键：会话 ID（解题流一次一个会话一条）
  solves: new Map<string, SolveJob>(),
  // 键：消息 ID → 讲题视频任务（每条消息至多一版，生成幂等）
  videos: new Map<number, VideoTask>(),
})

// 轮询去重：同一视频任务只允许一个轮询循环在跑
export const videoPolling = new Set<number>()
