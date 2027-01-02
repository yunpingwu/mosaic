<script setup lang="ts">
import { computed, defineAsyncComponent, onMounted, onBeforeUnmount, ref } from 'vue'
import { previewProductFile, type PreviewDescriptor, type ProductFile } from '../../api/chat'
import { API_BASE_URL } from '../../api/http'
import { renderMarkdown } from '../../utils/markdown'

const PdfViewer = defineAsyncComponent({
  loader: () => import('./PdfViewer.vue'),
  onError(_, _retry, fail) {
    previewError.value = '阅读器加载失败，请刷新页面或下载原文件。'
    fail()
  },
})
const props = defineProps<{ sessionId: string; file: Pick<ProductFile, 'filename' | 'rel_path'> }>()
defineEmits<{ list: []; close: [] }>()
const slides = /\.(pptx?|odp)$/i.test(props.file.filename)
const previewData = ref<PreviewDescriptor>()
const previewLoading = ref(true)
const previewError = ref('')
const previewSheet = ref(0)
const request = new AbortController()

onMounted(async () => {
  try {
    previewData.value = await previewProductFile(props.sessionId, props.file.rel_path, request.signal)
  } catch (error) {
    previewError.value = (error as Error).message
  } finally {
    previewLoading.value = false
  }
})
onBeforeUnmount(() => request.abort())

/** 后端返回的是 /assistant/... 相对路径；统一拼上 /api 基址 */
function apiUrl(path: string): string {
  return path.startsWith('http') ? path : `${API_BASE_URL}${path}`
}

const previewSrc = computed(() => (previewData.value?.url ? apiUrl(previewData.value.url) : ''))
/** 预览请求失败时仍给一个下载入口（raw 接口不依赖预览描述） */
const downloadHref = computed(() => {
  if (previewData.value?.download_url) return apiUrl(previewData.value.download_url)
  const params = new URLSearchParams({
    task_id: props.sessionId,
    path: props.file.rel_path,
    download: '1',
  })
  return apiUrl(`/assistant/file/raw?${params.toString()}`)
})
const activeSheet = computed(() => previewData.value?.sheets?.[previewSheet.value])
const rows = computed(() => activeSheet.value?.rows ?? previewData.value?.rows ?? [])
</script>

<template>
  <header class="drawer-head">
    <div class="preview-title">
      <strong>{{ file.filename }}</strong>
      <span>{{ file.rel_path }}</span>
    </div>
    <div class="preview-actions">
      <button type="button" class="text-btn" @click="$emit('list')">全部产物</button>
      <a
        v-if="previewSrc && (previewData?.kind === 'pdf' || previewData?.kind === 'image')"
        :href="previewSrc"
        target="_blank"
        rel="noopener"
      >新窗口</a>
      <a v-if="downloadHref" :href="downloadHref">下载</a>
      <button type="button" class="icon-btn" aria-label="关闭预览" @click="$emit('close')">✕</button>
    </div>
  </header>
  <PdfViewer v-if="!previewError && previewData?.kind === 'pdf'" :src="previewSrc" :slides="slides" />
  <div v-else class="preview-body">
    <p v-if="previewLoading" class="preview-state">正在生成预览…</p>
    <div v-else-if="previewError" class="preview-state preview-error">
      <p>{{ previewError }}</p>
      <a v-if="downloadHref" :href="downloadHref" class="preview-download-btn">下载原文件</a>
    </div>
    <template v-else-if="previewData">
      <div
        v-if="previewData.kind === 'markdown'"
        class="markdown-body preview-markdown"
        v-html="renderMarkdown(previewData.content ?? '')"
      ></div>
      <pre v-else-if="previewData.kind === 'text'" class="preview-text">{{ previewData.content }}</pre>
      <img
        v-else-if="previewData.kind === 'image'"
        class="preview-image"
        :src="previewSrc"
        :alt="file.filename"
      />
      <div v-else-if="previewData.kind === 'sheet' || previewData.kind === 'table'" class="preview-sheet">
        <div v-if="(previewData.sheets ?? []).length > 1" class="preview-sheet-tabs">
          <button
            v-for="(sheet, index) in (previewData.sheets ?? [])"
            :key="sheet.name"
            type="button"
            :class="{ active: index === previewSheet }"
            @click="previewSheet = index"
          >
            {{ sheet.name }}
          </button>
        </div>
        <div class="preview-table-wrap">
          <table class="preview-table">
            <thead v-if="rows.length">
              <tr>
                <th v-for="(cell, index) in rows[0]" :key="index">{{ cell }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="(row, rowIndex) in rows.slice(1)" :key="rowIndex">
                <td v-for="(cell, cellIndex) in row" :key="cellIndex">{{ cell }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
      <div v-else class="preview-state preview-download">
        <p>{{ previewData.reason || '该格式暂不支持预览，请下载原文件查看。' }}</p>
        <a v-if="downloadHref" :href="downloadHref" class="preview-download-btn">下载原文件</a>
      </div>
      <p v-if="previewData.truncated || activeSheet?.truncated" class="preview-truncated">
        内容较大，已截断显示；完整内容请下载原文件。
      </p>
    </template>
  </div>
</template>

<style scoped>
.drawer-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  flex-shrink: 0;
  padding: 13px 16px;
  border-bottom: 1px solid var(--line);
}

.preview-actions {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-shrink: 0;
  font-size: 13px;
}

.icon-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  padding: 0;
  border: 1px solid var(--line);
  border-radius: 6px;
  background: var(--paper);
  color: var(--ink-2);
  font-size: 14px;
  line-height: 1;
  cursor: pointer;
}

.icon-btn:hover:not(:disabled) {
  color: var(--accent);
  border-color: var(--accent);
  background: var(--accent-soft);
}

.icon-btn:disabled {
  opacity: 0.4;
  cursor: not-allowed;
}

.text-btn {
  border: none;
  background: none;
  padding: 0;
  color: var(--accent);
  font-size: 13px;
  cursor: pointer;
}

.text-btn:hover {
  text-decoration: underline;
}

.preview-title {
  display: flex;
  flex-direction: column;
  min-width: 0;
  gap: 2px;
}

.preview-title strong {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 14px;
  color: var(--ink);
}

.preview-title span {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--ink-3);
  font-family: var(--font-mono);
  font-size: 11px;
}

.preview-actions a {
  color: var(--accent);
  text-decoration: none;
}

.preview-actions a:hover {
  text-decoration: underline;
}

.preview-body {
  flex: 1;
  min-height: 0;
  overflow: auto;
  padding: 18px 22px 22px;
  background: var(--paper);
}

.preview-image {
  display: block;
  max-width: 100%;
  max-height: 100%;
  margin: 0 auto;
  border-radius: 6px;
}

.preview-markdown {
  max-width: 860px;
  margin: 0 auto;
}

.preview-text {
  margin: 0;
  padding: 14px 16px;
  overflow: auto;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 6px;
  color: var(--ink-2);
  font-family: var(--font-mono);
  font-size: 13px;
  line-height: 1.65;
  white-space: pre-wrap;
  word-break: break-word;
}

.preview-table-wrap {
  overflow: auto;
  border: 1px solid var(--line);
  border-radius: 6px;
  background: #fff;
}

.preview-table {
  width: 100%;
  border-collapse: collapse;
  color: var(--ink);
  font-size: 13px;
}

.preview-table th,
.preview-table td {
  padding: 7px 10px;
  border: 1px solid var(--line);
  text-align: left;
  vertical-align: top;
}

.preview-table th {
  position: sticky;
  top: 0;
  background: var(--surface);
  color: var(--ink);
  font-weight: 600;
}

.preview-sheet-tabs {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 10px;
}

.preview-sheet-tabs button {
  padding: 5px 11px;
  border: 1px solid var(--line);
  border-radius: 999px;
  background: var(--surface);
  color: var(--ink-2);
  font-size: 12px;
  cursor: pointer;
}

.preview-sheet-tabs button.active {
  border-color: var(--accent);
  background: var(--accent-soft);
  color: var(--accent);
}

.preview-state {
  padding: 40px 20px;
  text-align: center;
  color: var(--ink-2);
}

.preview-error {
  color: var(--bad);
}

.preview-download p {
  margin: 0;
  line-height: 1.7;
}

.preview-download-btn {
  display: inline-block;
  margin-top: 14px;
  padding: 8px 18px;
  border-radius: 999px;
  background: var(--accent);
  color: #fff;
  text-decoration: none;
  font-size: 13px;
}

.preview-truncated {
  margin: 12px 0 0;
  color: var(--ink-3);
  font-size: 12px;
}

@media (max-width: 720px) {
  .preview-body { padding: 12px; }
  .drawer-head { flex-wrap: wrap; gap: 8px; }
  .preview-actions { margin-left: auto; }
}
</style>
