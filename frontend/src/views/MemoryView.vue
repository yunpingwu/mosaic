<script setup lang="ts">
/**
 * 记忆面板：查看/新增/编辑/删除长期记忆，确认候选，查看情节记忆。
 * 记忆是用户可编辑的数据，不是模型规则；删除走后端软删除，检索立即不可见。
 */
import { computed, onMounted, ref } from 'vue'
import { useMessage } from 'naive-ui'
import {
  confirmMemory,
  createMemory,
  deleteMemory,
  listEpisodes,
  listMemories,
  rejectMemory,
  updateMemory,
} from '../api/memory'
import type { MemoryEpisode, MemoryItem, MemoryKind, MemoryStatus } from '../api/types'

const message = useMessage()
const memories = ref<MemoryItem[]>([])
const episodes = ref<MemoryEpisode[]>([])
const loading = ref(false)
const error = ref('')
const filterKind = ref<MemoryKind | ''>('')
const filterStatus = ref<MemoryStatus | 'all' | ''>('')

const draftContent = ref('')
const draftKind = ref<MemoryKind>('fact')
const draftImportance = ref(3)
const draftProject = ref('')
const creating = ref(false)

const editingId = ref('')
const editingContent = ref('')
const savingId = ref('')

const kindOptions = [
  { label: '全部类型', value: '' },
  { label: '事实', value: 'fact' },
  { label: '偏好', value: 'preference' },
  { label: '目标', value: 'goal' },
  { label: '项目', value: 'project' },
  { label: '流程', value: 'procedure' },
  { label: '进度', value: 'progress' },
]
const statusOptions = [
  { label: '生效 + 候选', value: '' },
  { label: '仅生效', value: 'active' },
  { label: '待确认', value: 'candidate' },
  { label: '已归档', value: 'archived' },
  { label: '全部', value: 'all' },
]
const importanceOptions = [1, 2, 3, 4, 5].map((value) => ({ label: `${value} 星`, value }))

const kindLabel: Record<string, string> = {
  fact: '事实',
  preference: '偏好',
  goal: '目标',
  project: '项目',
  procedure: '流程',
  progress: '进度',
}
const statusLabel: Record<string, string> = {
  active: '生效',
  candidate: '待确认',
  superseded: '已被替代',
  archived: '已归档',
}
const sourceLabel: Record<string, string> = {
  explicit: '显式保存',
  implicit: '自动抽取',
  deterministic: '确定性写入',
}

const activeCount = computed(() => memories.value.filter((item) => item.status === 'active').length)
const candidateCount = computed(() => memories.value.filter((item) => item.status === 'candidate').length)

async function load(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    const [rows, episodeRows] = await Promise.all([
      listMemories({ kind: filterKind.value, status: filterStatus.value, limit: 100 }),
      listEpisodes(10),
    ])
    memories.value = rows
    episodes.value = episodeRows
  } catch (err) {
    error.value = (err as Error).message
  } finally {
    loading.value = false
  }
}

async function submitCreate(): Promise<void> {
  const content = draftContent.value.trim()
  if (!content) {
    message.warning('先写一条要记住的内容')
    return
  }
  creating.value = true
  try {
    await createMemory({
      content,
      kind: draftKind.value,
      importance: draftImportance.value,
      ...(draftProject.value.trim() ? { project_id: draftProject.value.trim() } : {}),
    })
    draftContent.value = ''
    message.success('已保存')
    await load()
  } catch (err) {
    message.error((err as Error).message)
  } finally {
    creating.value = false
  }
}

function startEdit(item: MemoryItem): void {
  editingId.value = item.memory_id
  editingContent.value = item.content
}

async function saveEdit(item: MemoryItem): Promise<void> {
  const content = editingContent.value.trim()
  if (!content) return
  savingId.value = item.memory_id
  try {
    await updateMemory(item.memory_id, { content })
    editingId.value = ''
    message.success('已更新')
    await load()
  } catch (err) {
    message.error((err as Error).message)
  } finally {
    savingId.value = ''
  }
}

async function remove(item: MemoryItem): Promise<void> {
  try {
    await deleteMemory(item.memory_id)
    message.success('已删除')
    await load()
  } catch (err) {
    message.error((err as Error).message)
  }
}

async function decide(item: MemoryItem, approved: boolean): Promise<void> {
  try {
    if (approved) await confirmMemory(item.memory_id)
    else await rejectMemory(item.memory_id)
    message.success(approved ? '已确认' : '已拒绝')
    await load()
  } catch (err) {
    message.error((err as Error).message)
  }
}

onMounted(() => void load())
</script>

<template>
  <main class="memory-page">
    <header class="topbar">
      <div>
        <p class="eyebrow">LONG-TERM MEMORY</p>
        <h1>记忆</h1>
        <p class="subtitle">Agent 跨会话记住的偏好、目标、项目与进度；你可以随时修改或删除。</p>
      </div>
      <div class="stats">
        <span class="stat"><strong>{{ activeCount }}</strong> 生效</span>
        <span class="stat"><strong>{{ candidateCount }}</strong> 待确认</span>
      </div>
    </header>

    <section class="create-card">
      <p class="card-title">手动记一条</p>
      <textarea
        v-model="draftContent"
        class="memory-input"
        rows="2"
        maxlength="1000"
        placeholder="例如：写综述时喜欢先看提纲，再分节展开"
      />
      <div class="create-row">
        <n-select v-model:value="draftKind" :options="kindOptions.slice(1)" size="small" style="width: 120px" />
        <n-select v-model:value="draftImportance" :options="importanceOptions" size="small" style="width: 100px" />
        <input v-model="draftProject" class="project-input" placeholder="项目 ID（可选）" />
        <n-button type="primary" size="small" :loading="creating" @click="submitCreate">保存</n-button>
      </div>
    </section>

    <section class="list-panel">
      <div class="list-head">
        <p class="card-title">语义记忆</p>
        <div class="filters">
          <n-select
            v-model:value="filterKind"
            :options="kindOptions"
            size="small"
            style="width: 130px"
            @update:value="load"
          />
          <n-select
            v-model:value="filterStatus"
            :options="statusOptions"
            size="small"
            style="width: 140px"
            @update:value="load"
          />
          <n-button size="small" quaternary :loading="loading" @click="load">刷新</n-button>
        </div>
      </div>

      <p v-if="error" class="error">{{ error }}</p>
      <p v-else-if="loading && !memories.length" class="empty">读取中…</p>
      <p v-else-if="!memories.length" class="empty">还没有记忆。对话里说「记住……」，或在上方手动添加。</p>

      <div v-else class="memory-list">
        <article v-for="item in memories" :key="item.memory_id" class="memory-card" :class="item.status">
          <div class="memory-card-head">
            <span class="kind-badge">{{ kindLabel[item.kind] || item.kind }}</span>
            <span class="status-badge" :class="item.status">{{ statusLabel[item.status] || item.status }}</span>
            <span class="source">{{ sourceLabel[item.source] || item.source }}</span>
            <span class="importance">重要度 {{ item.importance }}</span>
            <span class="time">{{ item.updated_at?.slice(0, 10) }}</span>
          </div>

          <template v-if="editingId === item.memory_id">
            <textarea v-model="editingContent" class="memory-input edit" rows="3" maxlength="1000" />
            <div class="actions">
              <n-button size="tiny" :loading="savingId === item.memory_id" @click="saveEdit(item)">保存</n-button>
              <n-button size="tiny" quaternary @click="editingId = ''">取消</n-button>
            </div>
          </template>
          <template v-else>
            <p class="memory-content">{{ item.content }}</p>
            <div class="actions">
              <n-button v-if="item.status === 'candidate'" size="tiny" type="primary" @click="decide(item, true)">
                确认
              </n-button>
              <n-button v-if="item.status === 'candidate'" size="tiny" quaternary @click="decide(item, false)">
                拒绝
              </n-button>
              <n-button size="tiny" quaternary @click="startEdit(item)">编辑</n-button>
              <n-popconfirm @positive-click="remove(item)">
                <template #trigger>
                  <n-button size="tiny" quaternary type="error">删除</n-button>
                </template>
                删除后检索立即不可见，确定吗？
              </n-popconfirm>
            </div>
          </template>
        </article>
      </div>
    </section>

    <section v-if="episodes.length" class="list-panel">
      <div class="list-head">
        <p class="card-title">情节记忆</p>
        <span class="hint">会话结束时生成的摘要，用于「上次做到哪」</span>
      </div>
      <div class="episode-list">
        <article v-for="episode in episodes" :key="episode.memory_id" class="episode-card">
          <p class="memory-content">{{ episode.content }}</p>
          <div class="memory-card-head">
            <span class="time">{{ episode.updated_at?.slice(0, 16).replace('T', ' ') }}</span>
            <span v-for="topic in episode.topics" :key="topic" class="topic">{{ topic }}</span>
          </div>
        </article>
      </div>
    </section>
  </main>
</template>

<style scoped>
.memory-page {
  max-width: 980px;
  margin: 0 auto;
  padding: 42px 32px 64px;
}

.topbar {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: 24px;
  margin-bottom: 22px;
}

.eyebrow {
  margin: 0 0 6px;
  font-family: var(--font-mono);
  font-size: 11px;
  letter-spacing: 0.16em;
  color: var(--ink-3);
}

h1 {
  margin: 0;
  font-family: var(--font-display);
  font-size: 32px;
  letter-spacing: -0.03em;
}

.subtitle {
  margin: 8px 0 0;
  color: var(--ink-2);
  font-size: 14px;
  line-height: 1.7;
}

.stats {
  display: flex;
  gap: 10px;
  flex: none;
}

.stat {
  padding: 7px 12px;
  border: 1px solid var(--line);
  border-radius: 999px;
  background: var(--surface);
  font-family: var(--font-mono);
  font-size: 12px;
  color: var(--ink-2);
}

.stat strong {
  color: var(--ink);
}

.create-card,
.list-panel {
  padding: 16px 18px;
  border: 1px solid var(--line);
  border-radius: 12px;
  background: var(--surface);
  margin-bottom: 16px;
}

.card-title {
  margin: 0 0 10px;
  font-family: var(--font-mono);
  font-size: 11px;
  letter-spacing: 0.1em;
  color: var(--ink-3);
  text-transform: uppercase;
}

.memory-input {
  width: 100%;
  resize: vertical;
  padding: 10px 12px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--paper);
  color: var(--ink);
  font-family: inherit;
  font-size: 14.5px;
  line-height: 1.7;
  outline: none;
  box-sizing: border-box;
}

.memory-input:focus {
  border-color: var(--accent);
}

.memory-input.edit {
  margin-top: 8px;
}

.create-row {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 10px;
  flex-wrap: wrap;
}

.project-input {
  flex: 1;
  min-width: 140px;
  padding: 6px 10px;
  border: 1px solid var(--line);
  border-radius: 6px;
  background: var(--paper);
  color: var(--ink);
  font-family: inherit;
  font-size: 13px;
  outline: none;
}

.list-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 10px;
}

.list-head .card-title {
  margin: 0;
}

.filters {
  display: flex;
  gap: 8px;
}

.error {
  color: var(--bad);
  font-size: 13px;
}

.empty {
  color: var(--ink-3);
  font-size: 13px;
  line-height: 1.8;
}

.memory-list,
.episode-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.memory-card,
.episode-card {
  padding: 12px 14px;
  border: 1px solid var(--line);
  border-radius: 9px;
  background: var(--paper);
}

.memory-card.candidate {
  border-color: var(--accent);
  background: var(--accent-soft);
}

.memory-card.archived {
  opacity: 0.7;
}

.memory-card-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 6px;
  font-family: var(--font-mono);
  font-size: 11px;
  color: var(--ink-3);
}

.kind-badge,
.status-badge,
.topic {
  padding: 2px 7px;
  border-radius: 999px;
  background: var(--surface);
  border: 1px solid var(--line);
  color: var(--ink-2);
}

.status-badge.active {
  color: var(--accent-deep);
  border-color: var(--accent);
}

.status-badge.candidate {
  color: var(--accent-deep);
  border-color: var(--accent);
  background: var(--accent-soft);
}

.memory-content {
  margin: 0;
  font-size: 14.5px;
  line-height: 1.75;
  color: var(--ink);
  word-break: break-word;
}

.source,
.importance,
.time {
  color: var(--ink-3);
}

.actions {
  display: flex;
  justify-content: flex-end;
  gap: 6px;
  margin-top: 8px;
}

.hint {
  font-size: 12px;
  color: var(--ink-3);
}

@media (max-width: 720px) {
  .memory-page {
    padding: 28px 16px 48px;
  }

  .topbar {
    align-items: flex-start;
    flex-direction: column;
  }

  .list-head {
    align-items: flex-start;
    flex-direction: column;
  }
}
</style>
