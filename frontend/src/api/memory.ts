/* ============================================================
   API 层：长期记忆面板
   - 语义/项目/偏好记忆与情节记忆分开取
   - 写操作统一走 http（自动带 session cookie + CSRF）
   ============================================================ */

import type { MemoryEpisode, MemoryItem, MemoryKind, MemoryStatus } from './types'
import { http } from './http'

export interface MemoryListParams {
  limit?: number
  offset?: number
  kind?: MemoryKind | ''
  status?: MemoryStatus | 'all' | ''
  project_id?: string
}

/** GET /assistant/memories */
export async function listMemories(params: MemoryListParams = {}): Promise<MemoryItem[]> {
  const { data } = await http.get<{ items: MemoryItem[] }>('/assistant/memories', {
    params: {
      limit: params.limit ?? 100,
      offset: params.offset ?? 0,
      ...(params.kind ? { kind: params.kind } : {}),
      ...(params.status ? { status: params.status } : {}),
      ...(params.project_id ? { project_id: params.project_id } : {}),
    },
  })
  return data.items
}

/** POST /assistant/memories */
export async function createMemory(payload: {
  content: string
  kind: MemoryKind
  importance: number
  project_id?: string
  tags?: string[]
}): Promise<MemoryItem> {
  const { data } = await http.post<MemoryItem>('/assistant/memories', payload)
  return data
}

/** PATCH /assistant/memories/{id} */
export async function updateMemory(
  memoryId: string,
  patch: Partial<Pick<MemoryItem, 'content' | 'kind' | 'importance' | 'status' | 'project_id'>>,
): Promise<MemoryItem> {
  const { data } = await http.patch<MemoryItem>(
    `/assistant/memories/${encodeURIComponent(memoryId)}`,
    patch,
  )
  return data
}

/** DELETE /assistant/memories/{id}（后端软删除） */
export async function deleteMemory(memoryId: string): Promise<void> {
  await http.delete(`/assistant/memories/${encodeURIComponent(memoryId)}`)
}

/** POST /assistant/memories/{id}/confirm */
export async function confirmMemory(memoryId: string): Promise<MemoryItem> {
  const { data } = await http.post<MemoryItem>(
    `/assistant/memories/${encodeURIComponent(memoryId)}/confirm`,
  )
  return data
}

/** POST /assistant/memories/{id}/reject */
export async function rejectMemory(memoryId: string): Promise<MemoryItem> {
  const { data } = await http.post<MemoryItem>(
    `/assistant/memories/${encodeURIComponent(memoryId)}/reject`,
  )
  return data
}

/** GET /assistant/memories/episodes */
export async function listEpisodes(limit = 20): Promise<MemoryEpisode[]> {
  const { data } = await http.get<{ items: MemoryEpisode[] }>('/assistant/memories/episodes', {
    params: { limit },
  })
  return data.items
}
