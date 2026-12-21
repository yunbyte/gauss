// 聊天发送载荷：题目文字与可选的压缩后图片
export interface ChatSendPayload {
  text: string
  image: Blob | null
  imageUrl: string
}
