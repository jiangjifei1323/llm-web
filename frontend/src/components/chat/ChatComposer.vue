<script setup lang="ts">
defineProps<{
  loading: boolean
  modelValue: string
}>()

const emit = defineEmits<{
  'update:modelValue': [value: string]
  submit: []
  stop: []
}>()

function onKeydown(e: KeyboardEvent) {
  if (e.key === 'Enter' && !e.shiftKey) {
    e.preventDefault()
    emit('submit')
  }
}
</script>

<template>
  <footer class="composer-shell">
    <div class="composer-body">
      <textarea
        :value="modelValue"
        class="chat-input"
        placeholder="发消息或输入问题…"
        rows="2"
        @input="emit('update:modelValue', ($event.target as HTMLTextAreaElement).value)"
        @keydown="onKeydown"
      ></textarea>
      <button
        v-if="loading"
        type="button"
        class="send-btn stop"
        @click="emit('stop')"
      >
        停止
      </button>
      <button
        v-else
        type="button"
        class="send-btn"
        :disabled="!modelValue.trim()"
        @click="emit('submit')"
      >
        发送
      </button>
    </div>
  </footer>
</template>

<style scoped>
.composer-shell {
  width: min(820px, 100%);
  margin: 0 auto;
  padding: 12px 14px 12px;
  border: 1px solid #e6e8eb;
  border-radius: 18px;
  background: #fff;
  box-shadow: 0 8px 28px rgba(31, 35, 41, 0.06);
  box-sizing: border-box;
}

.composer-body {
  display: flex;
  align-items: flex-end;
  gap: 10px;
}

.chat-input {
  flex: 1;
  min-height: 52px;
  max-height: 160px;
  resize: none;
  padding: 8px 4px;
  border: none;
  background: transparent;
  color: #1f2329;
  font-size: 17px;
  font-family: inherit;
  line-height: 1.55;
  box-sizing: border-box;
}

.chat-input:focus {
  outline: none;
}

.chat-input::placeholder {
  color: #b0b4ba;
}

.send-btn {
  flex-shrink: 0;
  min-width: 76px;
  height: 38px;
  padding: 0 16px;
  border: none;
  border-radius: 999px;
  background: #1a7f37;
  color: #fff;
  font-size: 15px;
  font-weight: 600;
  cursor: pointer;
}

.send-btn:hover:not(:disabled) {
  background: #156b2e;
}

.send-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.send-btn.stop {
  background: #de5c5c;
}

.send-btn.stop:hover {
  background: #c94b4b;
}
</style>
