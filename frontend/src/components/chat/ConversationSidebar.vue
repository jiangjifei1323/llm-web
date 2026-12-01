<script setup lang="ts">
import { computed, nextTick, ref } from 'vue'

import {
  deleteConversation,
  renameConversation,
  type ConversationSummary,
} from '@/api/chat'

const props = defineProps<{
  conversations: ConversationSummary[]
  conversationId: string | null
  loading: boolean
  historyLoading: boolean
  username: string
  adminUser: boolean
}>()

const emit = defineEmits<{
  reset: []
  select: [id: string]
  search: [keyword: string]
  deleted: [id: string]
  error: [message: string]
  logout: []
  goAdmin: []
}>()

const searchKeyword = ref('')
let searchDebounceTimer: ReturnType<typeof setTimeout> | null = null

const userMenuOpen = ref(false)
const avatarText = computed(() =>
  props.username ? props.username.slice(0, 1).toUpperCase() : '?',
)

const editingId = ref('')
const editingTitle = ref('')
const renameSaving = ref(false)
let editInputEl: HTMLInputElement | null = null

const deletingId = ref('')
const pendingDelete = ref<ConversationSummary | null>(null)

function setEditInput(el: unknown) {
  editInputEl = el instanceof HTMLInputElement ? el : null
}

function onSearchInput() {
  if (searchDebounceTimer) clearTimeout(searchDebounceTimer)
  searchDebounceTimer = setTimeout(() => {
    emit('search', searchKeyword.value)
  }, 300)
}

async function startRename(conv: ConversationSummary) {
  editingId.value = conv.id
  editingTitle.value = conv.title
  await nextTick()
  editInputEl?.focus()
  editInputEl?.select()
}

function cancelRename() {
  editingId.value = ''
  editingTitle.value = ''
}

async function saveRename() {
  const id = editingId.value
  const title = editingTitle.value.trim()
  if (!id || !title || renameSaving.value) return
  renameSaving.value = true
  try {
    const saved = await renameConversation(id, title)
    const conv = props.conversations.find((item) => item.id === id)
    if (conv) conv.title = saved
    cancelRename()
  } catch (err) {
    emit('error', `重命名失败：${err instanceof Error ? err.message : '未知错误'}`)
  } finally {
    renameSaving.value = false
  }
}

function askDelete(conv: ConversationSummary) {
  if (props.loading || props.historyLoading || deletingId.value) return
  pendingDelete.value = conv
}

function cancelDelete() {
  if (deletingId.value) return
  pendingDelete.value = null
}

async function confirmDelete() {
  const conv = pendingDelete.value
  if (!conv || deletingId.value) return
  deletingId.value = conv.id
  try {
    await deleteConversation(conv.id)
    emit('deleted', conv.id)
    pendingDelete.value = null
  } catch (err) {
    emit('error', `删除失败：${err instanceof Error ? err.message : '未知错误'}`)
    pendingDelete.value = null
  } finally {
    deletingId.value = ''
  }
}

function formatTime(iso: string): string {
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return ''
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`
}

function onLogout() {
  userMenuOpen.value = false
  emit('logout')
}

function onGoAdmin() {
  userMenuOpen.value = false
  emit('goAdmin')
}
</script>

<template>
  <aside class="sidebar">
    <div class="brand-row">
      <span class="brand-name">问答助手</span>
    </div>

    <button class="new-chat-btn" type="button" :disabled="loading" @click="emit('reset')">
      + 新对话
    </button>

    <div class="search-box">
      <input
        v-model="searchKeyword"
        type="text"
        class="search-input"
        placeholder="搜索会话"
        @input="onSearchInput"
      />
    </div>

    <p class="section-label">最近</p>

    <p v-if="conversations.length === 0" class="conv-empty">
      {{ searchKeyword ? '未找到匹配会话' : '暂无历史会话' }}
    </p>
    <ul v-else class="conv-list">
      <li v-for="conv in conversations" :key="conv.id" class="conv-row">
        <form
          v-if="editingId === conv.id"
          class="conv-edit-form"
          @submit.prevent="saveRename"
        >
          <input
            v-model="editingTitle"
            :ref="setEditInput"
            class="conv-edit"
            maxlength="200"
            aria-label="会话名称"
            @keydown.esc="cancelRename"
          />
          <div class="edit-actions">
            <el-button
              type="primary"
              size="small"
              :disabled="renameSaving || !editingTitle.trim()"
              @click="saveRename"
            >
              保存
            </el-button>
            <el-button size="small" :disabled="renameSaving" @click="cancelRename">
              取消
            </el-button>
          </div>
        </form>
        <template v-else>
          <button
            class="conv-item"
            :class="{ active: conv.id === conversationId }"
            :disabled="loading || historyLoading"
            @click="emit('select', conv.id)"
          >
            <span class="conv-title">{{ conv.title }}</span>
            <span class="conv-meta">{{ formatTime(conv.updated_at) }}</span>
          </button>
          <button
            class="rename-btn"
            title="重命名"
            aria-label="重命名会话"
            :disabled="loading || historyLoading"
            @click="startRename(conv)"
          >
            ✎
          </button>
          <button
            class="delete-btn"
            title="删除"
            aria-label="删除会话"
            :disabled="loading || historyLoading || deletingId !== ''"
            @click="askDelete(conv)"
          >
            {{ deletingId === conv.id ? '…' : '✕' }}
          </button>
        </template>
      </li>
    </ul>

    <div class="user-area">
      <el-popover
        v-model:visible="userMenuOpen"
        placement="top-start"
        :width="180"
        trigger="click"
      >
        <template #reference>
          <button class="user-chip">
            <span class="avatar">{{ avatarText }}</span>
            <span class="chip-name">{{ username }}</span>
          </button>
        </template>
        <div class="pop-body">
          <p class="pop-username">{{ username }}</p>
          <el-button v-if="adminUser" type="primary" plain class="pop-btn" @click="onGoAdmin">
            后台管理
          </el-button>
          <el-button type="danger" plain class="pop-btn" :disabled="loading" @click="onLogout">
            退出登录
          </el-button>
        </div>
      </el-popover>
    </div>

    <el-dialog
      :model-value="pendingDelete !== null"
      title="删除会话"
      width="360px"
      @close="cancelDelete"
    >
      <p v-if="pendingDelete" class="dialog-text">
        确定删除「{{ pendingDelete.title }}」？删除后该会话从列表隐藏，历史消息仍保留在库内。
      </p>
      <template #footer>
        <el-button :disabled="deletingId !== ''" @click="cancelDelete">取消</el-button>
        <el-button
          type="danger"
          :loading="deletingId !== '' && deletingId === pendingDelete?.id"
          :disabled="deletingId !== ''"
          @click="confirmDelete"
        >
          删除
        </el-button>
      </template>
    </el-dialog>
  </aside>
</template>

<style scoped>
.sidebar {
  display: flex;
  flex-direction: column;
  flex-shrink: 0;
  width: 268px;
  padding: 14px 12px 12px;
  border-right: 1px solid #eef0f2;
  background: #f7f8fa;
  box-sizing: border-box;
}

.brand-row {
  padding: 4px 6px 12px;
}

.brand-name {
  color: #1f2329;
  font-size: 19px;
  font-weight: 700;
  letter-spacing: 0.02em;
}

.new-chat-btn {
  width: 100%;
  height: 40px;
  margin-bottom: 10px;
  border: 1px solid #dde2e8;
  border-radius: 10px;
  background: #fff;
  color: #1f2329;
  font-size: 15px;
  font-weight: 600;
  cursor: pointer;
}

.new-chat-btn:hover:not(:disabled) {
  border-color: #1a7f37;
  color: #1a7f37;
}

.new-chat-btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.search-box {
  margin-bottom: 12px;
}

.search-input {
  width: 100%;
  padding: 9px 12px;
  border: 1px solid transparent;
  border-radius: 10px;
  background: #eef0f3;
  font-size: 14px;
  box-sizing: border-box;
}

.search-input:focus {
  outline: none;
  border-color: #c9e4d2;
  background: #fff;
}

.section-label {
  margin: 0 6px 8px;
  color: #9aa0a6;
  font-size: 13px;
}

.conv-empty {
  flex: 1;
  margin-top: 24px;
  text-align: center;
  color: #aaa;
  font-size: 14px;
}

.conv-list {
  flex: 1;
  margin: 0;
  padding: 0;
  list-style: none;
  overflow-y: auto;
}

.conv-item {
  display: flex;
  flex-direction: column;
  gap: 3px;
  width: 100%;
  margin-bottom: 2px;
  padding: 9px 52px 9px 10px;
  border: none;
  border-radius: 10px;
  background: transparent;
  text-align: left;
  cursor: pointer;
}

.conv-item:hover:not(:disabled) {
  background: #eceef2;
}

.conv-item.active {
  background: #e7f3eb;
}

.conv-item:disabled {
  cursor: not-allowed;
  opacity: 0.6;
}

.conv-title {
  overflow: hidden;
  color: #2b2f36;
  font-size: 15px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.conv-meta {
  color: #9aa0a6;
  font-size: 12px;
}

.conv-row {
  position: relative;
}

.rename-btn,
.delete-btn {
  position: absolute;
  top: 8px;
  width: 22px;
  height: 22px;
  padding: 0;
  border: none;
  border-radius: 6px;
  background: transparent;
  color: #777;
  font-size: 13px;
  line-height: 1;
  opacity: 0;
  cursor: pointer;
}

.rename-btn {
  right: 30px;
}

.delete-btn {
  right: 6px;
}

.conv-row:hover .rename-btn,
.conv-row:hover .delete-btn,
.rename-btn:focus-visible,
.delete-btn:focus-visible {
  opacity: 0.7;
}

.rename-btn:hover:not(:disabled),
.rename-btn:focus-visible {
  background: #dfe3e8;
  color: #1a7f37;
  opacity: 1;
}

.delete-btn:hover:not(:disabled),
.delete-btn:focus-visible {
  background: #fdecec;
  color: #d33;
  opacity: 1;
}

.rename-btn:disabled,
.delete-btn:disabled {
  cursor: not-allowed;
  opacity: 0.2;
}

.conv-edit-form {
  margin-bottom: 4px;
  padding: 6px 8px 8px;
  border: 1px solid #bcdcc6;
  border-radius: 8px;
  background: #fff;
}

.conv-edit {
  width: 100%;
  padding: 4px 6px;
  border: 1px solid #d0d0d0;
  border-radius: 6px;
  font-size: 13px;
  font-family: inherit;
  box-sizing: border-box;
}

.conv-edit:focus {
  outline: none;
  border-color: #1a7f37;
}

.edit-actions {
  display: flex;
  justify-content: flex-end;
  gap: 6px;
  margin-top: 6px;
}

.user-area {
  position: relative;
  flex-shrink: 0;
  margin-top: 10px;
  padding-top: 10px;
  border-top: 1px solid #e8eaed;
}

.user-chip {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  padding: 8px 10px;
  border: none;
  border-radius: 12px;
  background: transparent;
  color: #555;
  font-size: 14px;
  cursor: pointer;
}

.user-chip:hover {
  background: #eceef2;
  color: #1f2329;
}

.avatar {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  border-radius: 50%;
  background: #1a7f37;
  color: #fff;
  font-size: 13px;
  font-weight: 600;
}

.chip-name {
  max-width: 160px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-weight: 500;
}

.pop-username {
  margin: 0 0 8px;
  color: #333;
  font-size: 14px;
  font-weight: 600;
}

.pop-btn {
  width: 100%;
  margin: 0 0 6px;
}

.pop-btn:last-child {
  margin-bottom: 0;
}

.dialog-text {
  margin: 0;
  color: #666;
  font-size: 13px;
  line-height: 1.6;
  word-break: break-all;
}
</style>
