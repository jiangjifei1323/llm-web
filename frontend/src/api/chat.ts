import { requestJson } from './http'

/** 本轮问答命中的参考资料（知识库片段或联网搜索） */
export interface ChatSource {
  content: string
  document_id?: number
  filename: string
  kb_id?: number
  score?: number
  /** web 来源的真实链接 */
  url?: string
  title?: string
  type?: 'kb' | 'web' | string
}

export interface ChatMessage {
  role: 'user' | 'assistant'
  content: string
  id?: number  // 消息 ID，用于反馈
  rating?: number  // 用户反馈：1=踩, 2=赞
  input_tokens?: number  // 输入 token 数（仅助手消息）
  output_tokens?: number  // 输出 token 数（仅助手消息）
  total_tokens?: number  // 总 token 数（仅助手消息）
  sources?: ChatSource[]  // 本轮命中的参考资料（仅助手消息）
}

/** 左侧会话列表的一条摘要 */
export interface ConversationSummary {
  id: string
  title: string
  updated_at: string
}

/** 当前用户的会话列表，按最近更新倒序。支持按标题搜索。 */
export function fetchConversations(keyword?: string): Promise<ConversationSummary[]> {
  const params = keyword ? `?keyword=${encodeURIComponent(keyword)}` : ''
  return requestJson<ConversationSummary[]>(`/api/conversations${params}`)
}

/** 某个会话的历史消息（role/content/id/rating 序列）。 */
export function fetchConversationMessages(conversationId: string): Promise<ChatMessage[]> {
  return requestJson<ChatMessage[]>(`/api/conversations/${conversationId}/messages`)
}

/** 修改会话名称，返回后端保存后的名称（已去空白、截断）。 */
export function renameConversation(conversationId: string, title: string): Promise<string> {
  return requestJson<{ id: string; title: string }>(`/api/conversations/${conversationId}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ title }),
  }).then((data) => data.title)
}

/** 软删除会话（后端只打删除标记，数据保留），返回被删除的会话 id。 */
export function deleteConversation(conversationId: string): Promise<string> {
  return requestJson<{ id: string; deleted: boolean }>(`/api/conversations/${conversationId}`, {
    method: 'DELETE',
  }).then((data) => data.id)
}

/** 提交消息反馈：rating=1 表示踩，rating=2 表示赞。 */
export function submitFeedback(messageId: number, rating: number): Promise<void> {
  return requestJson(`/api/messages/${messageId}/feedback`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ rating }),
  }).then(() => undefined)
}

/** 会话的 token 用量统计。 */
export interface ConversationUsage {
  input_tokens: number
  output_tokens: number
  total_tokens: number
  call_count: number
}

/** 获取指定会话的 token 用量。 */
export function fetchConversationUsage(conversationId: string): Promise<ConversationUsage> {
  return requestJson<ConversationUsage>(`/api/conversations/${conversationId}/usage`)
}
