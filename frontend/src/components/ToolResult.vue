<script setup lang="ts">
import { ref } from 'vue'
import { fetchToolResult } from '../api/chat'

const props = defineProps<{ session: string; resultId: string; preview: string }>()
const page = ref<string | null>(null)
const next = ref<number | null>(null)
const previous = ref<number[]>([])
const current = ref(0)
const loading = ref(false)
const failed = ref(false)

async function load(offset: number) {
  if (loading.value) return
  loading.value = true
  failed.value = false
  try {
    const data = await fetchToolResult(props.session, props.resultId, offset)
    if (offset > current.value) previous.value.push(current.value)
    if (offset < current.value) previous.value.pop()
    current.value = offset
    page.value = data.content
    next.value = data.next_offset
  } catch {
    failed.value = true
  } finally {
    loading.value = false
  }
}

function collapse() {
  page.value = null
  current.value = 0
  previous.value = []
  next.value = null
  failed.value = false
}
</script>

<template>
  <div class="result">
    <pre :key="current">{{ page ?? preview }}</pre>
    <div class="controls" :aria-busy="loading">
      <button v-if="page === null" type="button" :disabled="loading" @click="load(0)">
        {{ failed ? '重试' : '查看完整结果' }}
      </button>
      <template v-else>
        <button type="button" :disabled="loading" @click="collapse">收起</button>
        <template v-if="previous.length || next !== null">
          <button type="button" :disabled="loading || !previous.length" @click="load(previous[previous.length - 1])">上一页</button>
          <span>第 {{ previous.length + 1 }} 页</span>
          <button type="button" :disabled="loading || next === null" @click="next !== null && load(next)">下一页</button>
        </template>
      </template>
      <span v-if="loading" role="status">读取中…</span>
      <span v-if="failed" role="alert">无法读取完整结果，请稍后重试。</span>
    </div>
  </div>
</template>

<style scoped>
pre {
  margin: 6px 0 0;
  padding: 8px 10px;
  max-height: 320px;
  overflow: auto;
  background: var(--paper-deep);
  border: 1px solid var(--line);
  border-radius: 4px;
  font-size: 13px;
  line-height: 1.6;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  color: var(--ink-2);
}
.controls { display: flex; flex-wrap: wrap; align-items: center; gap: 12px; font-size: 13px; color: var(--ink-3); }
button { color: var(--accent); cursor: pointer; background: none; border: none; padding: 6px 0; font: inherit; }
button:hover { text-decoration: underline; }
button:disabled { opacity: .5; cursor: default; }
</style>
