<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'

import { clearAuth, fetchMe, getUsername, isAdmin } from '@/api/auth'
import {
  cancelAgentTask,
  resolveAgentApproval,
  resolveAgentClarification,
} from '@/api/agent'
import {
  fetchConversationMessages,
  fetchConversations,
  submitFeedback,
  type ChatMessage,
  type ConversationSummary,
} from '@/api/chat'
import { streamMessage } from '@/api/messages'
import ChatComposer from '@/components/chat/ChatComposer.vue'
import ChatMessageList from '@/components/chat/ChatMessageList.vue'
import ConversationSidebar from '@/components/chat/ConversationSidebar.vue'

const router = useRouter()
const username = ref(getUsername() ?? '')
const adminUser = ref(isAdmin())

const messages = ref<ChatMessage[]>([])
const input = ref('')
const loading = ref(false)
const errorMsg = ref('')
const messageListRef = ref<{ scrollToBottom: () => void } | null>(null)

const abortController = ref<AbortController | null>(null)
const activeTaskId = ref<string | null>(null)
const agentTrace = ref<string[]>([])

const conversations = ref<ConversationSummary[]>([])
const historyLoading = ref(false)
const activeTitle = computed(() => {
  if (!conversationId.value) return '新对话'
  return conversations.value.find((c) => c.id === conversationId.value)?.title || '对话'
})

const CONVERSATION_KEY = 'llm_conversation_id'
const conversationId = ref<string | null>(sessionStorage.getItem(CONVERSATION_KEY))

function errText(err: unknown): string {
  return err instanceof Error ? err.message : '未知错误'
}

function resetConversation() {
  messages.value = []
  errorMsg.value = ''
  conversationId.value = null
  sessionStorage.removeItem(CONVERSATION_KEY)
}

function scrollToBottom() {
  messageListRef.value?.scrollToBottom()
}

async function promptApproval(taskId: string, data: Record<string, unknown>) {
  if (!taskId) return
  const tool = String(data.tool || '')
  const risk = String(data.risk || '')
  const argsText = JSON.stringify(data.args ?? {}, null, 2)
  try {
    await ElMessageBox.confirm(
      `工具：${tool}\n风险：${risk}\n参数：\n${argsText}`,
      '需要人工审批',
      {
        distinguishCancelAndClose: true,
        confirmButtonText: '批准执行',
        cancelButtonText: '拒绝',
        type: 'warning',
        customClass: 'agent-approval-box',
      },
    )
    await resolveAgentApproval(taskId, { action: 'approve' })
    ElMessage.success('已批准，任务继续执行')
  } catch (action) {
    if (action === 'cancel') {
      try {
        await resolveAgentApproval(taskId, { action: 'reject', reason: '用户拒绝' })
        ElMessage.info('已拒绝该工具调用')
      } catch (err) {
        errorMsg.value = errText(err)
      }
    }
  }
}

async function promptClarification(taskId: string, data: Record<string, unknown>) {
  if (!taskId) return
  const question = String(data.question || '请补充完成任务所需的信息')
  const context = typeof data.context === 'string' && data.context ? `\n（${data.context}）` : ''
  const options = Array.isArray(data.options)
    ? data.options.filter((x): x is string => typeof x === 'string' && x.trim().length > 0)
    : []
  const hint = options.length ? `\n可选参考：${options.join(' / ')}` : ''
  try {
    const { value } = await ElMessageBox.prompt(
      `${question}${context}${hint}`,
      '需要补充信息',
      {
        confirmButtonText: '提交并继续',
        cancelButtonText: '取消',
        inputPlaceholder: '请输入补充说明',
        inputType: 'textarea',
        inputValidator: (v) => {
          if (!v || !String(v).trim()) return '请填写补充内容'
          if (String(v).trim().length > 4000) return '内容过长（最多 4000 字）'
          return true
        },
        customClass: 'agent-clarify-box',
      },
    )
    await resolveAgentClarification(taskId, { answer: String(value).trim() })
    ElMessage.success('已提交补充，任务继续执行')
  } catch (action) {
    if (action === 'cancel') {
      ElMessage.info('已取消补充；可稍后在轨迹中继续或停止任务')
    } else if (action instanceof Error) {
      errorMsg.value = action.message
    }
  }
}

function stopGeneration() {
  const taskId = activeTaskId.value
  if (abortController.value) {
    abortController.value.abort()
    abortController.value = null
  }
  if (taskId) {
    void cancelAgentTask(taskId).catch(() => undefined)
    activeTaskId.value = null
  }
  loading.value = false
}

async function copyMessage(content: string) {
  try {
    await navigator.clipboard.writeText(content)
    ElMessage.success('已复制到剪贴板')
  } catch {
    ElMessage.error('复制失败')
  }
}

async function handleFeedback(msg: ChatMessage, rating: number) {
  if (!msg.id) return
  try {
    await submitFeedback(msg.id, rating)
    msg.rating = rating
    ElMessage.success(rating === 2 ? '感谢点赞' : '已收到反馈')
  } catch {
    ElMessage.error('反馈提交失败')
  }
}

function logout() {
  clearAuth()
  sessionStorage.removeItem(CONVERSATION_KEY)
  void router.replace({ name: 'login' })
}

function goAdmin() {
  void router.push({ name: 'admin' })
}

async function loadConversations(keyword?: string) {
  try {
    conversations.value = await fetchConversations(keyword)
  } catch (err) {
    errorMsg.value = `会话列表加载失败：${errText(err)}`
  }
}

async function loadHistory(id: string) {
  errorMsg.value = ''
  historyLoading.value = true
  try {
    messages.value = await fetchConversationMessages(id)
    conversationId.value = id
    sessionStorage.setItem(CONVERSATION_KEY, id)
    scrollToBottom()
  } catch (err) {
    errorMsg.value = `历史消息加载失败：${errText(err)}`
  } finally {
    historyLoading.value = false
  }
}

function openConversation(id: string) {
  if (loading.value || historyLoading.value || id === conversationId.value) return
  void loadHistory(id)
}

function onConversationDeleted(id: string) {
  conversations.value = conversations.value.filter((item) => item.id !== id)
  if (conversationId.value === id) resetConversation()
}

onMounted(async () => {
  try {
    const me = await fetchMe()
    username.value = me.username
    adminUser.value = me.is_admin
  } catch {
    /* 令牌失效时 fetchMe 已跳转登录页 */
  }
  await loadConversations()
  if (conversationId.value) await loadHistory(conversationId.value)
})

async function submit() {
  const question = input.value.trim()
  if (!question || loading.value) return

  errorMsg.value = ''
  agentTrace.value = []
  messages.value.push({ role: 'user', content: question })
  input.value = ''
  loading.value = true

  abortController.value = new AbortController()
  activeTaskId.value = null

  scrollToBottom()

  const replyIndex = messages.value.length
  messages.value.push({ role: 'assistant', content: '' })

  try {
    const history = messages.value.slice(0, -2)
    await streamMessage(question, history, conversationId.value, {
      signal: abortController.value.signal,
      onMeta: (meta) => {
        if (meta.conversationId) {
          conversationId.value = meta.conversationId
          sessionStorage.setItem(CONVERSATION_KEY, meta.conversationId)
        }
        if (meta.taskId) activeTaskId.value = meta.taskId
        // 参考资料等 done 再展示，流式过程中不挂 sources
      },
      onDelta: (delta) => {
        const reply = messages.value[replyIndex]
        if (reply) reply.content += delta
        scrollToBottom()
      },
      onAgentEvent: (type, data) => {
        if (type === 'plan.updated') {
          const plan = data.plan
          if (Array.isArray(plan)) {
            const prefix = data.revised ? '重规划' : '计划'
            const reason = typeof data.reason === 'string' && data.reason ? `（${data.reason}）` : ''
            agentTrace.value.push(
              `${prefix}${reason}：` +
                plan.map((s: { title?: string }) => s.title || '').filter(Boolean).join(' → '),
            )
          }
        } else if (type === 'task.resumed') {
          agentTrace.value.push(
            data.reason === 'approval_resolved'
              ? '审批已处理，继续执行'
              : data.reason === 'clarification_resolved'
                ? '已收到补充信息，继续执行'
                : `任务恢复重试（第 ${String(data.retry_count || '')} 次）`,
          )
        } else if (type === 'approval.required') {
          agentTrace.value.push(
            `等待审批：${String(data.tool || '')}（风险 ${String(data.risk || '')}）`,
          )
          void promptApproval(String(activeTaskId.value || ''), data)
        } else if (type === 'approval.resolved') {
          agentTrace.value.push(
            `审批结果：${String(data.action || '')} → ${String(data.tool || '')}`,
          )
        } else if (type === 'clarification.required') {
          agentTrace.value.push(`等待补充：${String(data.question || '')}`)
          void promptClarification(String(activeTaskId.value || ''), data)
        } else if (type === 'clarification.resolved') {
          agentTrace.value.push(
            `已补充：${String(data.answer || '').slice(0, 80)}`,
          )
        } else if (type === 'message.reset') {
          const reply = messages.value[replyIndex]
          if (reply) reply.content = ''
        } else if (type === 'step.started') {
          agentTrace.value.push(`开始：${String(data.title || data.step_id || '')}`)
        } else if (type === 'tool.started') {
          agentTrace.value.push(`调用工具：${String(data.tool || '')}`)
        } else if (type === 'tool.finished') {
          agentTrace.value.push(
            `工具完成：${String(data.tool || '')}${data.ok === false ? '（失败）' : ''} — ${String(data.summary || '')}`,
          )
        }
        scrollToBottom()
      },
      onDone: (data) => {
        const reply = messages.value[replyIndex]
        if (reply) {
          if (data.messageId) reply.id = data.messageId
          if (data.inputTokens !== undefined) reply.input_tokens = data.inputTokens
          if (data.outputTokens !== undefined) reply.output_tokens = data.outputTokens
          if (data.totalTokens !== undefined) reply.total_tokens = data.totalTokens
          if (data.sources?.length) reply.sources = data.sources
        }
      },
      onError: (error) => {
        errorMsg.value = error
      },
    })
  } catch (err) {
    if (err instanceof DOMException && err.name === 'AbortError') {
      // 保留已生成的内容
    } else {
      errorMsg.value = errText(err)
      const reply = messages.value[replyIndex]
      if (reply && !reply.content) {
        messages.value.splice(replyIndex, 1)
        input.value = question
      }
    }
  } finally {
    loading.value = false
    abortController.value = null
    activeTaskId.value = null
    scrollToBottom()
    if (conversationId.value) {
      void loadConversations()
    }
  }
}
</script>

<template>
  <div class="chat-layout">
    <ConversationSidebar
      :conversations="conversations"
      :conversation-id="conversationId"
      :loading="loading"
      :history-loading="historyLoading"
      :username="username"
      :admin-user="adminUser"
      @reset="resetConversation"
      @select="openConversation"
      @search="loadConversations"
      @deleted="onConversationDeleted"
      @error="errorMsg = $event"
      @logout="logout"
      @go-admin="goAdmin"
    />

    <div class="chat-main">
      <header class="topbar">
        <h1 class="topbar-title">{{ activeTitle }}</h1>
      </header>

      <ChatMessageList
        ref="messageListRef"
        :messages="messages"
        :loading="loading"
        :history-loading="historyLoading"
        :agent-trace="agentTrace"
        @copy="copyMessage"
        @feedback="handleFeedback"
      />

      <p v-if="errorMsg" class="error">{{ errorMsg }}</p>

      <div class="composer-dock">
        <ChatComposer
          v-model="input"
          :loading="loading"
          @submit="submit"
          @stop="stopGeneration"
        />
      </div>
    </div>
  </div>
</template>

<style scoped>
.chat-layout {
  display: flex;
  height: 100vh;
  background: #f7f8fa;
  color: #1f2329;
  font-family: -apple-system, 'Segoe UI', 'PingFang SC', 'Microsoft YaHei', sans-serif;
}

.chat-main {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-width: 0;
  height: 100vh;
  background: #fff;
}

.topbar {
  flex-shrink: 0;
  display: flex;
  align-items: center;
  height: 52px;
  padding: 0 24px;
  border-bottom: 1px solid #eef0f2;
}

.topbar-title {
  margin: 0;
  max-width: 70%;
  overflow: hidden;
  color: #1f2329;
  font-size: 17px;
  font-weight: 600;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.composer-dock {
  flex-shrink: 0;
  padding: 8px 24px 20px;
  background: linear-gradient(180deg, rgba(255, 255, 255, 0) 0%, #fff 28%);
}

.error {
  margin: 0 auto 8px;
  max-width: 820px;
  width: 100%;
  color: #d33;
  font-size: 14px;
  text-align: left;
  box-sizing: border-box;
  padding: 0 4px;
}

@media (max-width: 900px) {
  .topbar,
  .composer-dock {
    padding-left: 14px;
    padding-right: 14px;
  }
}
</style>
