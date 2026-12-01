import { getToken, handleUnauthorized } from './auth'
import type { ChatMessage, ChatSource } from './chat'

export interface StreamMessageHandlers {
  signal?: AbortSignal
  onMeta?: (meta: {
    mode?: 'chat' | 'agent'
    conversationId?: string
    taskId?: string | null
    model?: string
    sources?: ChatSource[]
    phase?: string
  }) => void
  onDelta?: (delta: string) => void
  onAgentEvent?: (event: string, data: Record<string, unknown>) => void
  onDone?: (data: {
    messageId?: number
    inputTokens?: number
    outputTokens?: number
    totalTokens?: number
    sources?: ChatSource[]
  }) => void
  onError?: (error: string) => void
}

/**
 * 统一消息流：后端自动分流 chat / agent，前端只订一条 SSE。
 * 事件信封 type = meta | delta | agent | done | error。
 */
export async function streamMessage(
  message: string,
  history: ChatMessage[],
  conversationId: string | null | undefined,
  handlers: StreamMessageHandlers,
): Promise<void> {
  const token = getToken()
  const resp = await fetch('/api/messages/stream', {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    body: JSON.stringify({
      message,
      history,
      ...(conversationId ? { conversation_id: conversationId } : {}),
    }),
    signal: handlers.signal,
  })

  if (resp.status === 401) {
    handleUnauthorized()
    throw new Error('登录已过期，请重新登录')
  }
  if (!resp.ok || !resp.body) {
    const raw = await resp.text().catch(() => '')
    let detail = raw
    try {
      detail = (JSON.parse(raw) as { detail?: string }).detail ?? raw
    } catch {
      // 非 JSON
    }
    throw new Error(`请求失败（${resp.status}）：${detail}`)
  }

  const reader = resp.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  let streamError: string | null = null

  for (;;) {
    const { done, value } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })

    let sep: number
    while ((sep = buffer.indexOf('\n\n')) !== -1) {
      const rawEvent = buffer.slice(0, sep)
      buffer = buffer.slice(sep + 2)

      if (rawEvent.startsWith(':')) continue

      const dataLines = rawEvent
        .split('\n')
        .filter((line) => line.startsWith('data:'))
        .map((line) => line.slice(5).trim())
      if (!dataLines.length) continue

      const payload = dataLines.join('\n')
      if (payload === '[DONE]') {
        if (streamError) throw new Error(streamError)
        return
      }

      const parsed = JSON.parse(payload) as Record<string, unknown>
      const type = String(parsed.type || '')

      if (type === 'meta') {
        handlers.onMeta?.({
          mode: parsed.mode === 'agent' ? 'agent' : parsed.mode === 'chat' ? 'chat' : undefined,
          conversationId:
            typeof parsed.conversation_id === 'string' ? parsed.conversation_id : undefined,
          taskId: typeof parsed.task_id === 'string' ? parsed.task_id : null,
          model: typeof parsed.model === 'string' ? parsed.model : undefined,
          sources: Array.isArray(parsed.sources) ? (parsed.sources as ChatSource[]) : undefined,
          phase: typeof parsed.phase === 'string' ? parsed.phase : undefined,
        })
        continue
      }

      if (type === 'delta' && typeof parsed.delta === 'string' && parsed.delta) {
        handlers.onDelta?.(parsed.delta)
        continue
      }

      if (type === 'agent') {
        const event = typeof parsed.event === 'string' ? parsed.event : ''
        handlers.onAgentEvent?.(event, parsed)
        continue
      }

      if (type === 'done') {
        handlers.onDone?.({
          messageId: typeof parsed.message_id === 'number' ? parsed.message_id : undefined,
          inputTokens: typeof parsed.input_tokens === 'number' ? parsed.input_tokens : undefined,
          outputTokens: typeof parsed.output_tokens === 'number' ? parsed.output_tokens : undefined,
          totalTokens: typeof parsed.total_tokens === 'number' ? parsed.total_tokens : undefined,
          sources: Array.isArray(parsed.sources) ? (parsed.sources as ChatSource[]) : undefined,
        })
        continue
      }

      if (type === 'error') {
        const err = typeof parsed.error === 'string' ? parsed.error : '请求失败'
        streamError = err
        handlers.onError?.(err)
        continue
      }
    }
  }

  if (streamError) throw new Error(streamError)
}
