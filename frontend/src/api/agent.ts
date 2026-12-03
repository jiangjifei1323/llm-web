import { getToken, handleUnauthorized } from './auth'
import { requestJson } from './http'

export interface AgentTaskView {
  id: string
  conversation_id: string
  status: string
  mode: string
  plan?: unknown
  error?: string | null
  result_message_id?: number | null
  used_llm_calls: number
  used_tool_calls: number
  used_tokens: number
}

export function cancelAgentTask(taskId: string): Promise<void> {
  return requestJson(`/api/agent/tasks/${taskId}/cancel`, { method: 'POST' }).then(
    () => undefined,
  )
}

export type ApprovalAction = 'approve' | 'reject' | 'edit'

export function resolveAgentApproval(
  taskId: string,
  body: { action: ApprovalAction; args?: Record<string, unknown>; reason?: string },
): Promise<{ id: string; status: string; action: string }> {
  return requestJson(`/api/agent/tasks/${taskId}/approvals`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
}

export function resolveAgentClarification(
  taskId: string,
  body: { answer: string },
): Promise<{ id: string; status: string }> {
  return requestJson(`/api/agent/tasks/${taskId}/clarifications`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
}

export function downloadAgentAudit(taskId: string): Promise<void> {
  const token = getToken()
  return fetch(`/api/agent/tasks/${taskId}/audit`, {
    headers: {
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
  }).then(async (resp) => {
    if (resp.status === 401) {
      handleUnauthorized()
      throw new Error('登录已过期，请重新登录')
    }
    if (!resp.ok) {
      throw new Error(`导出审计失败（${resp.status}）`)
    }
    const blob = await resp.blob()
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `agent-audit-${taskId}.json`
    a.click()
    URL.revokeObjectURL(url)
  })
}

export function fetchAgentTask(taskId: string): Promise<AgentTaskView> {
  return requestJson<AgentTaskView>(`/api/agent/tasks/${taskId}`)
}
