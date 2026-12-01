<script setup lang="ts">
import { nextTick, ref } from 'vue'
import { CopyDocument, SortDown, SortUp } from '@element-plus/icons-vue'

import type { ChatMessage } from '@/api/chat'
import MarkdownRenderer from '@/components/MarkdownRenderer.vue'

defineProps<{
  messages: ChatMessage[]
  loading: boolean
  historyLoading: boolean
  agentTrace: string[]
}>()

const emit = defineEmits<{
  copy: [content: string]
  feedback: [msg: ChatMessage, rating: number]
}>()

const listRef = ref<HTMLElement | null>(null)
let scrollRaf: number | null = null

function scrollToBottom() {
  if (scrollRaf !== null) return
  scrollRaf = requestAnimationFrame(() => {
    scrollRaf = null
    void nextTick(() => {
      listRef.value?.scrollTo({ top: listRef.value.scrollHeight })
    })
  })
}

function excerpt(text: string, max = 160): string {
  const flat = text.replace(/\s+/g, ' ').trim()
  return flat.length > max ? `${flat.slice(0, max)}…` : flat
}

/** 仅展示知识库召回；无 kb 命中则不渲染参考资料区 */
function kbSources(sources: ChatMessage['sources']) {
  if (!sources?.length) return []
  return sources.filter(
    (s) =>
      (typeof s.kb_id === 'number' || s.type === 'kb' || (!s.url && !!s.filename)) &&
      (typeof s.score !== 'number' || s.score > 0),
  )
}

defineExpose({ scrollToBottom })
</script>

<template>
  <div ref="listRef" class="message-scroll">
    <div class="message-column">
      <p v-if="historyLoading" class="empty-tip">历史消息加载中…</p>
      <p v-else-if="messages.length === 0" class="empty-tip">有什么想了解或要做的吗？</p>

      <div
        v-for="(msg, index) in messages"
        :key="index"
        class="message-row"
        :class="msg.role"
      >
        <div
          class="bubble"
          :class="{
            thinking:
              msg.role === 'assistant' &&
              !msg.content &&
              loading &&
              index === messages.length - 1,
          }"
        >
          <ul
            v-if="msg.role === 'assistant' && index === messages.length - 1 && agentTrace.length"
            class="agent-trace"
          >
            <li v-for="(line, ti) in agentTrace" :key="ti">{{ line }}</li>
          </ul>

          <template v-if="msg.role === 'assistant' && msg.content">
            <MarkdownRenderer
              :content="msg.content"
              :streaming="loading && index === messages.length - 1"
            />
            <div v-if="!loading || index !== messages.length - 1" class="message-actions">
              <button class="action-btn" title="复制" @click="emit('copy', msg.content)">
                <el-icon><CopyDocument /></el-icon>
              </button>
              <button
                class="action-btn"
                :class="{ active: msg.rating === 2 }"
                title="点赞"
                @click="emit('feedback', msg, 2)"
              >
                <el-icon><SortUp /></el-icon>
              </button>
              <button
                class="action-btn"
                :class="{ active: msg.rating === 1 }"
                title="踩"
                @click="emit('feedback', msg, 1)"
              >
                <el-icon><SortDown /></el-icon>
              </button>
              <span v-if="msg.total_tokens" class="token-info">
                {{ msg.total_tokens }} tokens
              </span>
            </div>
          </template>
          <template v-else-if="msg.role !== 'assistant' || !agentTrace.length">
            {{ msg.content || (loading && index === messages.length - 1 ? '思考中…' : '') }}
          </template>

          <template v-for="refs in [kbSources(msg.sources)]" :key="`refs-${index}`">
            <details v-if="refs.length" class="sources">
              <summary>
                <span class="sources-label">参考资料 {{ refs.length }} 条</span>
                <span class="sources-hint">知识库召回依据</span>
              </summary>
              <ol class="sources-list">
                <li v-for="(src, si) in refs" :key="si" class="source-item">
                  <div class="source-head">
                    <span class="source-index">[{{ si + 1 }}]</span>
                    <a
                      v-if="src.url"
                      class="source-name source-link"
                      :href="src.url"
                      :title="src.url"
                      target="_blank"
                      rel="noopener noreferrer"
                    >{{ src.title || src.filename || src.url }}</a>
                    <span v-else class="source-name" :title="src.filename">{{ src.filename }}</span>
                    <span
                      v-if="typeof src.score === 'number' && !Number.isNaN(src.score)"
                      class="source-score"
                    >相关度 {{ Math.round(src.score * 100) }}%</span>
                  </div>
                  <p v-if="src.content" class="source-content" :title="src.content">
                    {{ excerpt(src.content) }}
                  </p>
                </li>
              </ol>
            </details>
          </template>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.message-scroll {
  flex: 1;
  overflow-y: auto;
  padding: 8px 24px 12px;
}

.message-column {
  width: min(820px, 100%);
  margin: 0 auto;
  display: flex;
  flex-direction: column;
  gap: 18px;
  padding: 12px 0 8px;
}

.empty-tip {
  margin: 22vh 0 0;
  text-align: center;
  color: #a0a4ab;
  font-size: 17px;
}

.message-row {
  display: flex;
  width: 100%;
}

.message-row.user {
  justify-content: flex-end;
}

.message-row.assistant {
  justify-content: flex-start;
}

.bubble {
  max-width: 100%;
  word-break: break-word;
  line-height: 1.75;
  font-size: 17px;
  color: #1f2329;
}

.message-row.user .bubble {
  max-width: min(560px, 88%);
  padding: 10px 14px;
  border-radius: 16px;
  background: #f0f2f5;
  color: #1f2329;
}

.message-row.assistant .bubble {
  width: 100%;
  padding: 2px 2px 0;
  background: transparent;
}

.message-row.assistant .bubble :deep(p) {
  margin: 8px 0;
}

.message-row.assistant .bubble :deep(p:first-child) {
  margin-top: 0;
}

.message-row.assistant .bubble :deep(p:last-child) {
  margin-bottom: 0;
}

.bubble.thinking {
  color: #999;
}

.agent-trace {
  margin: 0 0 12px;
  padding: 10px 12px;
  list-style: none;
  border-radius: 12px;
  background: #f7f8fa;
  color: #606266;
  font-size: 13px;
  line-height: 1.55;
}

.agent-trace li + li {
  margin-top: 4px;
}

.sources {
  margin-top: 10px;
  padding: 8px 10px;
  border: 1px solid #eef0f2;
  border-radius: 12px;
  background: #fafbfc;
  font-size: 13px;
}

.sources summary {
  display: flex;
  align-items: center;
  gap: 8px;
  cursor: pointer;
  color: #1a7f37;
  list-style: none;
}

.sources summary::-webkit-details-marker {
  display: none;
}

.sources-label {
  font-weight: 600;
}

.sources-hint {
  color: #aaa;
  font-size: 12px;
}

.sources-list {
  margin: 6px 0 0;
  padding: 0;
  list-style: none;
}

.source-item {
  margin-top: 6px;
  padding-top: 6px;
  border-top: 1px dashed #e6e6e6;
}

.source-head {
  display: flex;
  align-items: baseline;
  gap: 6px;
}

.source-index {
  color: #1a7f37;
  font-weight: 600;
}

.source-name {
  overflow: hidden;
  color: #555;
  font-weight: 600;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.source-link {
  color: #1677ff;
  text-decoration: none;
}

.source-link:hover {
  text-decoration: underline;
}

.source-score {
  flex-shrink: 0;
  margin-left: auto;
  color: #999;
  font-size: 12px;
}

.source-content {
  margin: 2px 0 0;
  color: #777;
  line-height: 1.5;
}

.message-actions {
  display: flex;
  gap: 2px;
  margin-top: 8px;
  opacity: 0;
  transition: opacity 0.15s ease;
}

.message-row.assistant:hover .message-actions {
  opacity: 1;
}

.action-btn {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  padding: 0;
  border: none;
  border-radius: 8px;
  background: transparent;
  color: #8a9099;
  font-size: 15px;
  cursor: pointer;
}

.action-btn:hover {
  background: #f0f2f5;
  color: #1a7f37;
}

.action-btn.active {
  color: #1a7f37;
  background: #e8f5ec;
}

.token-info {
  margin-left: 8px;
  align-self: center;
  font-size: 13px;
  color: #a0a4ab;
}

@media (max-width: 900px) {
  .message-scroll {
    padding-left: 14px;
    padding-right: 14px;
  }
}
</style>
