<script setup lang="ts">
/**
 * 公开分享页：只读展示 /shares/{id} 快照，不需要登录。
 * 回答直接渲染 markdown（与对话页共用 .chat-page .markdown-body 全局样式），
 * 引用短 id 同样回绑成上标编号与来源卡片。
 */
import { onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { fetchShare } from '../api/chat'
import type { Citation, ShareResponse } from '../api/types'
import { renderMarkdown } from '../utils/markdown'

const route = useRoute()
const share = ref<ShareResponse | null>(null)
const loading = ref(true)
const error = ref('')

function renderAnswer(content: string, citations?: Citation[]): string {
  if (!citations?.length) return renderMarkdown(content)
  const indexById = new Map(citations.map((citation, index) => [citation.id, index + 1]))
  const decorated = content.replace(/\[(ch_[A-Za-z0-9]{4,20})\]/g, (raw, id: string) => {
    const number = indexById.get(id)
    return number ? `<sup class="cite-ref" title="来源 ${number}">[${number}]</sup>` : raw
  })
  return renderMarkdown(decorated)
}

async function loadShare(): Promise<void> {
  const shareId = Array.isArray(route.params.shareId) ? route.params.shareId[0] : route.params.shareId
  if (!shareId) {
    loading.value = false
    error.value = '分享链接无效'
    return
  }
  loading.value = true
  error.value = ''
  try {
    share.value = await fetchShare(String(shareId))
  } catch (err) {
    share.value = null
    error.value = (err as Error).message || '分享内容加载失败'
  } finally {
    loading.value = false
  }
}

onMounted(() => {
  void loadShare()
})

watch(
  () => route.params.shareId,
  () => {
    void loadShare()
  },
)
</script>

<template>
  <main class="chat-page share-page">
    <header class="share-topbar">
      <a class="share-brand" href="/" aria-label="Mosaic 首页">
        <span class="share-brand-glyph" aria-hidden="true">M</span>
        <span>Mosaic</span>
      </a>
      <span class="share-tag">对话分享</span>
    </header>

    <div class="share-shell">
      <p v-if="loading" class="share-state">正在加载分享内容…</p>
      <div v-else-if="error" class="share-state share-state-error">
        <p class="share-state-title">无法查看此分享</p>
        <p>{{ error }}</p>
      </div>
      <template v-else-if="share">
        <div class="share-head">
          <h1 class="share-title">{{ share.title || '分享的对话' }}</h1>
          <p class="share-meta">共 {{ share.turns.length }} 轮对话</p>
        </div>

        <section v-for="(turn, index) in share.turns" :key="index" class="share-turn">
          <div class="share-question">
            <span class="share-role">提问</span>
            <p class="share-question-text">{{ turn.question }}</p>
          </div>
          <div class="share-answer">
            <span class="share-role">回答</span>
            <div class="share-answer-card">
              <div class="markdown-body" v-html="renderAnswer(turn.answer, turn.citations)"></div>
              <section v-if="turn.citations?.length" class="share-citations" aria-label="参考来源">
                <p class="share-citations-title">参考来源</p>
                <div
                  v-for="(citation, ci) in turn.citations"
                  :key="citation.id || ci"
                  class="share-citation"
                >
                  <span class="share-citation-index">{{ ci + 1 }}</span>
                  <span class="share-citation-body">
                    <strong>{{ citation.kb_name || '知识库' }}</strong>
                    <template v-if="citation.location"> · {{ citation.location }}</template>
                    <template v-if="citation.snippet"> — {{ citation.snippet }}</template>
                  </span>
                </div>
              </section>
            </div>
          </div>
        </section>

        <footer class="share-footer">由 Mosaic 生成 · 只读分享</footer>
      </template>
    </div>
  </main>
</template>

<style scoped>
.share-page {
  min-height: 100vh;
  padding: 0 20px 64px;
  background: var(--bg);
}

.share-topbar {
  display: flex;
  align-items: center;
  gap: 10px;
  max-width: 860px;
  margin: 0 auto;
  padding: 20px 0 28px;
}

.share-brand {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-family: var(--font-display);
  font-size: 15px;
  font-weight: 700;
  color: var(--ink);
}

.share-brand-glyph {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 26px;
  height: 26px;
  border-radius: 7px;
  background: linear-gradient(145deg, var(--accent), #3b82f6);
  color: #fff;
  font-size: 14px;
  font-weight: 800;
}

.share-tag {
  padding: 2px 7px;
  border-radius: 999px;
  background: var(--paper);
  color: var(--ink-3);
  font-size: 11px;
}

.share-shell {
  max-width: 860px;
  margin: 0 auto;
}

.share-state {
  padding: 60px 0;
  text-align: center;
  color: var(--ink-2);
  font-size: 14px;
}

.share-state-error {
  color: var(--bad);
}

.share-state-title {
  margin: 0 0 8px;
  font-size: 16px;
  font-weight: 600;
}

.share-head {
  padding-bottom: 18px;
  margin-bottom: 22px;
  border-bottom: 1px solid var(--line);
}

.share-title {
  margin: 0;
  font-family: var(--font-display);
  font-size: 24px;
  font-weight: 700;
  line-height: 1.4;
  letter-spacing: -0.02em;
  color: var(--ink);
}

.share-meta {
  margin: 8px 0 0;
  color: var(--ink-3);
  font-size: 12.5px;
}

.share-turn {
  display: flex;
  flex-direction: column;
  gap: 14px;
  margin-bottom: 28px;
}

.share-question,
.share-answer {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 6px;
}

.share-question {
  align-items: flex-end;
}

.share-role {
  padding: 2px 7px;
  border-radius: 5px;
  background: var(--paper);
  color: var(--ink-3);
  font-size: 11px;
}

.share-question-text {
  max-width: min(80%, 680px);
  margin: 0;
  padding: 11px 14px;
  border-radius: 11px 11px 4px 11px;
  background: var(--accent-soft);
  color: var(--ink);
  font-size: 15px;
  line-height: 1.7;
  white-space: pre-wrap;
  word-break: break-word;
}

.share-answer-card {
  width: 100%;
  padding: 14px 16px;
  border-radius: 11px;
  background: var(--paper);
}

.share-citations {
  margin-top: 12px;
  padding-top: 10px;
  border-top: 1px dashed var(--line);
}

.share-citations-title {
  margin: 0 0 6px;
  font-family: var(--font-mono);
  font-size: 11px;
  letter-spacing: 0.08em;
  color: var(--ink-3);
}

.share-citation {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 5px 0;
  color: var(--ink-2);
  font-size: 12.5px;
  line-height: 1.6;
}

.share-citation-index {
  flex: none;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 18px;
  height: 18px;
  margin-top: 1px;
  border-radius: 5px;
  background: var(--accent-soft);
  color: var(--accent-deep);
  font-family: var(--font-mono);
  font-size: 11px;
}

.share-citation-body {
  min-width: 0;
  word-break: break-word;
}

.share-footer {
  margin-top: 36px;
  padding-top: 16px;
  border-top: 1px solid var(--line);
  color: var(--ink-3);
  font-size: 12px;
  text-align: center;
}

@media (max-width: 720px) {
  .share-page {
    padding: 0 14px 48px;
  }

  .share-title {
    font-size: 20px;
  }

  .share-question-text {
    max-width: 92%;
  }
}
</style>
