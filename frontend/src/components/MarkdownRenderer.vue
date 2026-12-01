<script setup lang="ts">
import { onUnmounted, ref, watch } from 'vue'
import { Marked } from 'marked'
import type { Tokens } from 'marked'
import hljs from 'highlight.js'
import DOMPurify from 'dompurify'

import 'highlight.js/styles/github.css'

const props = withDefaults(
  defineProps<{
    content: string
    /** 流式输出中：节流渲染，并补全未闭合代码块以便可读 */
    streaming?: boolean
  }>(),
  { streaming: false },
)

function escapeHtml(text: string): string {
  return text
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;')
}

function makeCodeRenderer(highlight: boolean) {
  return {
    code({ text, lang }: Tokens.Code) {
      let body: string
      if (highlight && lang && hljs.getLanguage(lang)) {
        body = hljs.highlight(text, { language: lang }).value
      } else if (highlight) {
        body = hljs.highlightAuto(text).value
      } else {
        body = escapeHtml(text)
      }
      const langClass = lang ? ` language-${lang}` : ''
      return `<pre><code class="hljs${langClass}">${body}</code></pre>\n`
    },
  }
}

const markedFull = new Marked({
  breaks: true,
  gfm: true,
  renderer: makeCodeRenderer(true),
})

const markedStream = new Marked({
  breaks: true,
  gfm: true,
  renderer: makeCodeRenderer(false),
})

/** 补全未闭合的围栏，避免流式中半截代码块把后面内容全吃进 pre */
function closeIncompleteFences(text: string): string {
  const fences = text.match(/^```/gm)
  if (fences && fences.length % 2 === 1) {
    return `${text}\n\`\`\``
  }
  return text
}

function toSafeHtml(content: string, streaming: boolean): string {
  if (!content) return ''
  const source = streaming ? closeIncompleteFences(content) : content
  const parser = streaming ? markedStream : markedFull
  const rawHtml = parser.parse(source, { async: false }) as string
  const safe = DOMPurify.sanitize(rawHtml)
  if (!streaming) return safe
  return `${safe}<span class="stream-caret" aria-hidden="true"></span>`
}

const renderedHtml = ref('')
let throttleTimer: ReturnType<typeof setTimeout> | null = null
let dirty = false

function flush() {
  renderedHtml.value = toSafeHtml(props.content, props.streaming)
}

watch(
  () => [props.content, props.streaming] as const,
  ([, streaming]) => {
    if (!streaming) {
      if (throttleTimer) {
        clearTimeout(throttleTimer)
        throttleTimer = null
      }
      dirty = false
      flush()
      return
    }

    // 流式：约 50ms 节流，兼顾实时感与解析开销
    if (throttleTimer) {
      dirty = true
      return
    }
    flush()
    throttleTimer = setTimeout(() => {
      throttleTimer = null
      if (dirty) {
        dirty = false
        flush()
      }
    }, 48)
  },
  { immediate: true },
)

onUnmounted(() => {
  if (throttleTimer) clearTimeout(throttleTimer)
})
</script>

<template>
  <div class="markdown-body" v-html="renderedHtml"></div>
</template>

<style scoped>
.markdown-body {
  line-height: 1.75;
  word-break: break-word;
  color: #1f2329;
  font-size: 17px;
}

.markdown-body :deep(.stream-caret) {
  display: inline-block;
  width: 2px;
  height: 1.05em;
  margin-left: 2px;
  vertical-align: -0.15em;
  background: #1a7f37;
  animation: md-caret 0.9s steps(1) infinite;
}

@keyframes md-caret {
  0%,
  45% {
    opacity: 1;
  }
  50%,
  100% {
    opacity: 0;
  }
}

.markdown-body :deep(pre) {
  background: #f6f8fa;
  border-radius: 6px;
  padding: 12px 16px;
  overflow-x: auto;
  margin: 12px 0;
  border: 1px solid #e5e7eb;
}

.markdown-body :deep(code) {
  font-family: 'Consolas', 'Monaco', 'Courier New', monospace;
  font-size: 14px;
  background: transparent;
}

.markdown-body :deep(p code),
.markdown-body :deep(li code) {
  background: #f0f0f0;
  padding: 2px 6px;
  border-radius: 4px;
  font-size: 13px;
}

.markdown-body :deep(table) {
  border-collapse: collapse;
  width: 100%;
  margin: 12px 0;
}

.markdown-body :deep(th),
.markdown-body :deep(td) {
  border: 1px solid #ddd;
  padding: 8px 12px;
  text-align: left;
}

.markdown-body :deep(th) {
  background: #f6f8fa;
  font-weight: 600;
}

.markdown-body :deep(ul),
.markdown-body :deep(ol) {
  padding-left: 24px;
  margin: 8px 0;
}

.markdown-body :deep(li) {
  margin: 4px 0;
}

.markdown-body :deep(li p) {
  margin: 4px 0;
}

.markdown-body :deep(blockquote) {
  border-left: 4px solid #ddd;
  padding-left: 12px;
  color: #666;
  margin: 8px 0;
}

.markdown-body :deep(a) {
  color: #1a7f37;
  text-decoration: none;
}

.markdown-body :deep(a:hover) {
  text-decoration: underline;
}

.markdown-body :deep(h1),
.markdown-body :deep(h2),
.markdown-body :deep(h3),
.markdown-body :deep(h4) {
  margin-top: 16px;
  margin-bottom: 8px;
  font-weight: 600;
  line-height: 1.25;
}

.markdown-body :deep(h1) {
  font-size: 1.5em;
}

.markdown-body :deep(h2) {
  font-size: 1.3em;
}

.markdown-body :deep(h3) {
  font-size: 1.15em;
}

.markdown-body :deep(h4) {
  font-size: 1em;
}

.markdown-body :deep(p) {
  margin: 8px 0;
}

.markdown-body :deep(p:first-child) {
  margin-top: 0;
}

.markdown-body :deep(p:last-child) {
  margin-bottom: 0;
}
</style>
